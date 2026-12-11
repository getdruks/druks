"""Add the machine settings of the agent boxes and of Chat's box.

Revision ID: a7d41c9e52b8
Revises: d4a8f1c26b73
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7d41c9e52b8"
down_revision: str | Sequence[str] | None = "d4a8f1c26b73"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "settings",
        sa.Column("agent_machine", sa.String(), nullable=False, server_default=""),
    )
    op.add_column(
        "settings",
        sa.Column("chat_machine", sa.String(), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("settings", "chat_machine")
    op.drop_column("settings", "agent_machine")
