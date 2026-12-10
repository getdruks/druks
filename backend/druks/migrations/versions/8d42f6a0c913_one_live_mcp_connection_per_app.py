"""An app holds at most one live MCP connection.

Revision ID: 8d42f6a0c913
Revises: 2ea19a205700
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8d42f6a0c913"
down_revision: str | Sequence[str] | None = "2ea19a205700"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_vault_one_mcp_link",
        "vault",
        [sa.text("(identity ->> 'app')")],
        unique=True,
        postgresql_where=sa.text(
            "kind = 'session' AND audience = 'service:mcp' AND revoked_at IS NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_vault_one_mcp_link", table_name="vault")
