"""An app holds at most one live MCP connection.

Revision ID: 8d42f6a0c913
Revises: b7c3e9d2a614
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8d42f6a0c913"
down_revision: str | Sequence[str] | None = "b7c3e9d2a614"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_vault_one_mcp_connection",
        "vault",
        [sa.text("(identity ->> 'app')")],
        unique=True,
        postgresql_where=sa.text(
            "kind = 'session' AND audience = 'service:mcp' AND revoked_at IS NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_vault_one_mcp_connection", table_name="vault")
