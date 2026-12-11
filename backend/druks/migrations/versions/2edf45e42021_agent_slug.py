"""Give each saved agent a slug, which the file of a workflow names it by."""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "2edf45e42021"
down_revision: str | Sequence[str] | None = "d4a8f1c26b73"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agents", sa.Column("slug", sa.String(), nullable=True))
    connection = op.get_bind()
    taken = set()
    # The oldest agent of two names that give one slug keeps the slug. A deleted agent
    # takes no slug from a live one.
    for agent_id, name, is_deleted in connection.execute(
        sa.text(
            "SELECT id, name, deleted_at IS NOT NULL FROM agents "
            "WHERE kind = 'published' ORDER BY id"
        )
    ).all():
        made = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "agent"
        slug = made
        number = 2
        while not is_deleted and slug in taken:
            slug = f"{made}-{number}"
            number += 1
        if not is_deleted:
            taken.add(slug)
        connection.execute(
            sa.text("UPDATE agents SET slug = :slug WHERE id = :id"),
            {"slug": slug, "id": agent_id},
        )
    op.create_index(
        "agents_slug_key",
        "agents",
        ["slug"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND kind = 'published'"),
    )
    op.create_check_constraint("agents_slug_check", "agents", "kind = 'draft' OR slug IS NOT NULL")


def downgrade() -> None:
    op.drop_constraint("agents_slug_check", "agents", type_="check")
    op.drop_index("agents_slug_key", table_name="agents")
    op.drop_column("agents", "slug")
