"""Add the releases of the installation and their catalog."""

import sqlalchemy as sa
from alembic import op

revision = "c3f1a86b2d74"
down_revision = "5e1f0c8b7a34"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "releases",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("made_with", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "installation",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("current_release", sa.String(), sa.ForeignKey("releases.id")),
        sa.Column("previous_release", sa.String(), sa.ForeignKey("releases.id")),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="installation_singleton"),
    )
    op.create_table(
        "catalog_records",
        sa.Column(
            "release_id",
            sa.String(),
            sa.ForeignKey("releases.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("stamp", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column("record", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("catalog_records")
    op.drop_table("installation")
    op.drop_table("releases")
