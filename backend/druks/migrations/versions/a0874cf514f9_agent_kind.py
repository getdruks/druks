"""Keep the draft that a preview runs as an agent of the kind draft."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a0874cf514f9"
down_revision = "374ba383bafc"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agents",
        sa.Column("kind", sa.String(), server_default=sa.text("'published'"), nullable=False),
    )
    op.add_column("agents", sa.Column("published_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "agents_published_id_fkey",
        "agents",
        "agents",
        ["published_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.drop_index("agents_name_lower_key", table_name="agents")
    op.create_index(
        "agents_name_lower_key",
        "agents",
        [sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND kind = 'published'"),
    )
    # A preview that kept its draft on the conversation has no draft agent to run.
    op.execute(
        "UPDATE chat_conversations SET deleted_at = now() "
        "WHERE kind = 'preview' AND deleted_at IS NULL"
    )
    op.drop_column("chat_conversations", "draft")


def downgrade() -> None:
    op.add_column(
        "chat_conversations",
        sa.Column("draft", postgresql.JSONB(none_as_null=True), nullable=True),
    )
    op.execute("DELETE FROM agents WHERE kind = 'draft'")
    op.drop_index("agents_name_lower_key", table_name="agents")
    op.create_index(
        "agents_name_lower_key",
        "agents",
        [sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.drop_constraint("agents_published_id_fkey", "agents", type_="foreignkey")
    op.drop_column("agents", "published_id")
    op.drop_column("agents", "kind")
