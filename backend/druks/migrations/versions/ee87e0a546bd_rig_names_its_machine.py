"""A repo's rig names its machine in druks.toml instead of asking for a size, so the rig
that each repo's profile keeps loses its cpu and memory_gb. The rig then runs on the
default machine until the next profile of its repo reads ``rig.machine``."""

from collections.abc import Sequence

from alembic import op

revision: str = "ee87e0a546bd"
down_revision: str | Sequence[str] | None = "e7a4c9b2d613"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE project_repos "
        "SET profile = profile #- '{effective,rig,cpu}' #- '{effective,rig,memory_gb}' "
        "WHERE jsonb_typeof(profile #> '{effective,rig}') = 'object'"
    )


def downgrade() -> None:
    # The size does not come back. The rig runs at the provider's default size.
    op.execute(
        "UPDATE project_repos SET profile = profile #- '{effective,rig,machine}' "
        "WHERE jsonb_typeof(profile #> '{effective,rig}') = 'object'"
    )
