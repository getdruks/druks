"""Name the room where the conversation of a schedule's run reports."""

import sqlalchemy as sa
from alembic import op

revision = "b41f0c6d92ae"
down_revision = "e62c54b71138"
branch_labels = None
depends_on = None


_ONE_PER_THREAD = "connection_id IS NOT NULL AND deleted_at IS NULL"


def _replace_user_index(where: str) -> None:
    op.drop_index("chat_conversations_user_idx", table_name="chat_conversations")
    op.create_index(
        "chat_conversations_user_idx",
        "chat_conversations",
        ["connection_id", "account_id", "user_id", "thread_id", "agent_id"],
        unique=True,
        postgresql_where=sa.text(where),
        postgresql_nulls_not_distinct=True,
    )


def upgrade() -> None:
    op.add_column(
        "chat_conversations",
        sa.Column(
            "room_conversation_id",
            sa.String(),
            sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_index(
        "chat_conversations_room_idx",
        "chat_conversations",
        ["room_conversation_id"],
        postgresql_where=sa.text("room_conversation_id IS NOT NULL"),
    )
    # Two runs that posted nothing yet are both at the top of their room.
    _replace_user_index(
        f"{_ONE_PER_THREAD} AND (room_conversation_id IS NULL OR strpos(thread_id, ':') > 0)"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE chat_conversations SET deleted_at = now() "
        "WHERE room_conversation_id IS NOT NULL AND strpos(thread_id, ':') = 0"
    )
    _replace_user_index(_ONE_PER_THREAD)
    op.drop_column("chat_conversations", "room_conversation_id")
