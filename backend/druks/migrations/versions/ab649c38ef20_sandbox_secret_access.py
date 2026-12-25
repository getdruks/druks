"""Keep the access level of each sandbox secret."""

import sqlalchemy as sa
from alembic import op

revision = "ab649c38ef20"
down_revision = "e636dceb11da"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sandbox_secret_refs", sa.Column("access", sa.String(), nullable=False, server_default="")
    )
    op.alter_column("sandbox_secret_refs", "access", server_default=None)


def downgrade() -> None:
    op.drop_column("sandbox_secret_refs", "access")
