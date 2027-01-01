"""Store the agent and destination of each schedule."""

import sqlalchemy as sa
from alembic import op

revision = "a92fd7c50b18"
down_revision = "a4d9e17c20b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "schedules",
        sa.Column("agent_id", sa.String(), sa.ForeignKey("agents.id", ondelete="CASCADE")),
    )
    op.add_column("schedules", sa.Column("source", sa.String()))
    op.add_column("schedules", sa.Column("room_id", sa.String()))
    op.alter_column("schedules", "conversation_id", nullable=True)
    op.execute(
        "UPDATE schedules SET agent_id = chat.agent_id "
        "FROM chat_conversations AS chat WHERE chat.id = schedules.conversation_id"
    )
    op.execute(
        "UPDATE schedules SET source = 'slack', room_id = chat.thread_id, conversation_id = NULL "
        "FROM chat_conversations AS chat "
        "WHERE chat.id = schedules.conversation_id AND chat.kind = 'schedule'"
    )
    # No conversation stands for a room any more. Each one keeps its messages as a web chat,
    # so a reply there stays out of the room.
    op.execute(
        "UPDATE chat_conversations SET kind = 'workflow', source = 'web', "
        "connection_id = NULL, user_id = NULL, thread_id = '' WHERE kind = 'schedule'"
    )
    op.create_check_constraint(
        "schedules_destination_check",
        "schedules",
        "num_nonnulls(conversation_id, room_id) = 1 AND (room_id IS NULL) = (source IS NULL)",
    )
    op.create_index(
        "durable_runs_schedule_idx",
        "durable_runs",
        ["schedule_id", sa.text("created_at DESC")],
        postgresql_where=sa.text("schedule_id IS NOT NULL"),
    )
    op.add_column("chat_conversations", sa.Column("written_at", sa.DateTime(timezone=True)))
    op.execute(
        """
        UPDATE chat_conversations AS chat SET written_at = first_message.created_at
        FROM (
            SELECT conversation_id, min(created_at) AS created_at
            FROM chat_messages
            WHERE role = 'user' AND NOT is_internal
            GROUP BY conversation_id
        ) AS first_message
        WHERE chat.id = first_message.conversation_id
        """
    )
    op.create_index(
        "chat_conversations_listed_idx",
        "chat_conversations",
        ["account_id"],
        postgresql_where=sa.text(
            "deleted_at IS NULL AND (kind <> 'workflow' OR written_at IS NOT NULL)"
        ),
    )


def downgrade() -> None:
    op.drop_index("chat_conversations_listed_idx", table_name="chat_conversations")
    op.drop_column("chat_conversations", "written_at")
    op.drop_index("durable_runs_schedule_idx", table_name="durable_runs")
    op.drop_constraint("schedules_destination_check", "schedules")
    # A schedule for a room has no conversation to go back to. The downgrade fails on it
    # instead of discarding the schedule.
    op.alter_column("schedules", "conversation_id", nullable=False)
    op.drop_column("schedules", "room_id")
    op.drop_column("schedules", "source")
    op.drop_column("schedules", "agent_id")
