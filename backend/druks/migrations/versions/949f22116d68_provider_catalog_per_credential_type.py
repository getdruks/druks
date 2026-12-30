"""Keep a model list for each type of login at a provider, beside the shared list that the
key reads. Each stored list becomes a shared list.

Revision ID: 949f22116d68
Revises: a8e10f428101
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "949f22116d68"
down_revision = "a8e10f428101"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "provider_catalogs",
        sa.Column("credential_type", sa.String(), nullable=False, server_default="api_key"),
    )
    op.alter_column("provider_catalogs", "credential_type", server_default=None)
    op.drop_constraint("provider_catalogs_pkey", "provider_catalogs", type_="primary")
    op.create_primary_key(
        "provider_catalogs_pkey", "provider_catalogs", ["provider", "credential_type"]
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM provider_catalogs WHERE credential_type <> 'api_key'"))
    op.drop_constraint("provider_catalogs_pkey", "provider_catalogs", type_="primary")
    op.create_primary_key("provider_catalogs_pkey", "provider_catalogs", ["provider"])
    op.drop_column("provider_catalogs", "credential_type")
