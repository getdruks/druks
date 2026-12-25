"""Mark the step facts of manifest files as feed only

Revision ID: c41e7a9d2b60
Revises: b6d1f04a9c37
Create Date: 2026-12-25 16:10:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c41e7a9d2b60"
down_revision: str | Sequence[str] | None = "b6d1f04a9c37"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """The runtime of a manifest file now marks these facts when it records them. The
    facts that it recorded before get the same mark, so that none becomes a line of
    SubjectActivity."""
    op.execute(
        """
        UPDATE events
        SET payload = payload || jsonb_build_object('is_feed_only', true)
        WHERE type IN (
            'fields.written',
            'step.skipped',
            'workflow.not_started',
            'changes.requested',
            'run.stopped'
        )
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE events
        SET payload = payload - 'is_feed_only'
        WHERE payload -> 'is_feed_only' IS NOT NULL
        """
    )
