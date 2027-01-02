"""web reads no pickle, so two facts of the runs that exist move to where it can read them.

What a run waits on becomes portable JSON. web reads the event "waiting_on" of a run to know
whether an answer has a taker. A run that waits already set the event, and it sets the event
again only for its next wait.

A run that failed on a changed step gets its failure_kind. A retry goes on from that step, and
it reads the kind to know so."""

import base64
import json
import pickle

import sqlalchemy as sa
from alembic import op

revision = "5e1f0c8b7a34"
down_revision = "e3b7a1c94d52"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "UPDATE durable_runs SET failure_kind = 'step_changed' WHERE failure_kind IS NULL "
            "AND failure LIKE 'The code of the workflow changed while it worked. It did %'"
        )
    )
    # DBOS keeps each event twice: the last value, and the value of each step, which a retry
    # copies to its own run.
    for table in ("workflow_events", "workflow_events_history"):
        # Alembic on its own, without druks init-db, can meet a database with no DBOS.
        if not bind.scalar(sa.text("SELECT to_regclass(:table)"), {"table": f"dbos.{table}"}):
            continue
        values = bind.scalars(
            sa.text(
                f"SELECT DISTINCT value FROM dbos.{table} WHERE key = 'waiting_on' "
                "AND serialization IS DISTINCT FROM 'portable_json'"
            )
        )
        for value in values.all():
            topic = pickle.loads(base64.b64decode(value))
            bind.execute(
                sa.text(
                    f"UPDATE dbos.{table} SET value = :topic, serialization = 'portable_json' "
                    "WHERE key = 'waiting_on' AND value = :value "
                    "AND serialization IS DISTINCT FROM 'portable_json'"
                ),
                {"topic": json.dumps(topic), "value": value},
            )


def downgrade() -> None:
    """Nothing to undo: DBOS reads each event by the serialization that its row names, and the
    kind of a failure is true on both sides."""
