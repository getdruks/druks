"""Keep what each service reads from its provider through each connection."""

import sqlalchemy as sa
from alembic import op

revision = "50e30d248fcc"
down_revision = "ab83bf3027d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "service_facts",
        sa.Column("secret_id", sa.String(), nullable=False),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["secret_id"], ["vault.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("secret_id"),
    )


def downgrade() -> None:
    op.drop_table("service_facts")
