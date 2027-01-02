"""Keep the manifest files of each release, and the release of each run."""

import sqlalchemy as sa
from alembic import op

revision = "d2c84e6f9b15"
down_revision = "c3f1a86b2d74"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "release_codes",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "manifest_texts",
        sa.Column("digest", sa.String(), primary_key=True),
        sa.Column("text", sa.Text(), nullable=False),
    )
    op.create_table(
        "release_files",
        sa.Column(
            "release_id",
            sa.String(),
            sa.ForeignKey("releases.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("kind", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column("file_name", sa.String(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("digest", sa.String(), sa.ForeignKey("manifest_texts.digest"), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    )
    # The code that the image holds and nothing more: the digest of no packages.
    code = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    op.execute(f"INSERT INTO release_codes (id, created_at) VALUES ('{code}', now())")
    op.add_column("releases", sa.Column("parent_id", sa.String(), sa.ForeignKey("releases.id")))
    op.add_column("releases", sa.Column("code_id", sa.String(), sa.ForeignKey("release_codes.id")))
    op.add_column("releases", sa.Column("files_digest", sa.String()))
    op.add_column("releases", sa.Column("state", sa.String()))
    op.add_column("releases", sa.Column("problems", sa.JSON()))
    op.add_column(
        "releases", sa.Column("made_by", sa.String(), sa.ForeignKey("accounts.id", ondelete="RESTRICT"))
    )
    op.add_column("releases", sa.Column("activated_at", sa.DateTime(timezone=True)))
    # The files of an older release were in the folder, which the next ``druks init-db`` reads,
    # so it has no digest of them. No worker starts with it again.
    op.execute(f"UPDATE releases SET code_id = '{code}', state = 'live'")
    op.alter_column("releases", "code_id", nullable=False)
    op.alter_column("releases", "state", nullable=False)
    # No foreign key: a run keeps the name of its release after Druks removed the release.
    op.add_column("durable_runs", sa.Column("release_id", sa.String()))


def downgrade() -> None:
    op.drop_column("durable_runs", "release_id")
    for column in (
        "activated_at",
        "made_by",
        "problems",
        "state",
        "files_digest",
        "code_id",
        "parent_id",
    ):
        op.drop_column("releases", column)
    op.drop_table("release_files")
    op.drop_table("manifest_texts")
    op.drop_table("release_codes")
