"""A key can act in the chats of one chat box only."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7a4c9b2d613"
down_revision: str | Sequence[str] | None = "d5f8a2c61e94"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("personal_access_tokens", sa.Column("sandbox_scope", sa.String(), nullable=True))
    # A key with one of these names holds no chat box. Each box mints the key of its own
    # name at its next turn, and each schedule at its next call.
    op.execute(
        "UPDATE personal_access_tokens SET revoked_at = now() "
        "WHERE name IN ('druks.chat MCP', 'druks.schedules MCP') AND revoked_at IS NULL"
    )


def downgrade() -> None:
    op.drop_column("personal_access_tokens", "sandbox_scope")
