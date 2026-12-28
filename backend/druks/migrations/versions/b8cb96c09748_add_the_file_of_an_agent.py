"""Add the file of an agent

Revision ID: b8cb96c09748
Revises: c302ff6b5a57
Create Date: 2026-12-28 17:45:20.570667
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = 'b8cb96c09748'
down_revision: str | Sequence[str] | None = 'c302ff6b5a57'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agents", sa.Column("file_name", sa.String(), nullable=True))
    op.add_column("agents", sa.Column("file_hash", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("agents", "file_hash")
    op.drop_column("agents", "file_name")
