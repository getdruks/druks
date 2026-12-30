"""receipts and actions

Revision ID: app_server_0001
Revises:
Create Date: 2026-12-28 18:30:43.690958
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "app_server_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "druks_actions",
        sa.Column("position", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("call_id", sa.String(), nullable=False),
        sa.Column("app", sa.String(), nullable=True),
        sa.Column("account_id", sa.String(), nullable=True),
        sa.Column("delivery", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("event", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("op", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tries", sa.Integer(), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_druks_actions_call_id"), "druks_actions", ["call_id"], unique=False)
    op.create_index(op.f("ix_druks_actions_position"), "druks_actions", ["position"], unique=False)
    op.create_table(
        "druks_receipts",
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("run_id", "position"),
    )


def downgrade() -> None:
    op.drop_table("druks_receipts")
    op.drop_index(op.f("ix_druks_actions_position"), table_name="druks_actions")
    op.drop_index(op.f("ix_druks_actions_call_id"), table_name="druks_actions")
    op.drop_table("druks_actions")
