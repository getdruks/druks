"""Keep Meta account names on service cards.

The card of a Meta service held a list of account IDs. It now holds the name of each
account by its ID, and only an install reads a name from Meta. So each ID is its own name
until an admin installs the service again. The downgrade keeps the IDs and drops the names.

Revision ID: ddab315beb4b
Revises: 48a93ed72cf5
"""

from collections.abc import Sequence

from alembic import op


revision: str = "ddab315beb4b"
down_revision: str | Sequence[str] | None = "48a93ed72cf5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        UPDATE vault
        SET identity = jsonb_set(identity, '{accounts}', (
            SELECT COALESCE(jsonb_object_agg(id, id), '{}')
            FROM jsonb_array_elements_text(identity->'accounts') AS accounts(id)
        ))
        WHERE kind = 'static' AND audience IN ('service:facebook_pages', 'service:instagram')
          AND jsonb_typeof(identity->'accounts') = 'array'
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE vault
        SET identity = jsonb_set(identity, '{accounts}', (
            SELECT COALESCE(jsonb_agg(id ORDER BY id), '[]')
            FROM jsonb_object_keys(identity->'accounts') AS accounts(id)
        ))
        WHERE kind = 'static' AND audience IN ('service:facebook_pages', 'service:instagram')
          AND jsonb_typeof(identity->'accounts') = 'object'
    """)
