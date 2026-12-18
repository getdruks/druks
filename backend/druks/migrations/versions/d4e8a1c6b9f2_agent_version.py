"""An agent counts the saves of its editor, so that a form opened before a save cannot
overwrite it."""

import sqlalchemy as sa
from alembic import op

revision = "d4e8a1c6b9f2"
down_revision = "d4e8a2c6f1b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agents", sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False)
    )


def downgrade() -> None:
    op.drop_column("agents", "version")
