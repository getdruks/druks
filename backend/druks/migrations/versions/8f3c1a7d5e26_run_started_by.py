"""Record which runs a watcher or another workflow started."""

from alembic import op
from sqlalchemy import text

revision = "8f3c1a7d5e26"
down_revision = "5d3b8e1f7a42"
branch_labels = None
depends_on = None


def _execute(statement: str) -> None:
    # A fresh install migrates before DBOS creates its schema.
    if op.get_bind().execute(text("SELECT to_regclass('dbos.workflow_status')")).scalar():
        op.execute(text(statement))


def upgrade() -> None:
    _execute(
        """
        UPDATE dbos.workflow_status AS status
        SET attributes = coalesce(status.attributes, '{}') || jsonb_build_object(
            'started_by',
            CASE
                WHEN starter.kind IN (SELECT name FROM watcher_positions) THEN 'watcher'
                ELSE 'workflow'
            END
        )
        FROM durable_runs AS run, durable_runs AS starter
        WHERE run.id = status.workflow_uuid AND starter.id = status.parent_workflow_id
        """
    )


def downgrade() -> None:
    _execute(
        "UPDATE dbos.workflow_status SET attributes = attributes - 'started_by' "
        "WHERE attributes ? 'started_by'"
    )
