"""Use the first words a person wrote to name each untitled Slack conversation."""

from alembic import op

revision = "e62c54b71138"
down_revision = "c398c3e0d156"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
        WITH messages AS (
            SELECT message.conversation_id, message.created_at, message.id,
                   regexp_replace(
                       message.body,
                       '<@[^>]+>|<(#)C[A-Z0-9]+\|([^>]+)>|'
                       '<https?://[^>|]+\|([^>]+)>|<(https?://[^>|]+)>',
                       '\1\2\3\4', 'g'
                   ) AS body
            FROM chat_messages AS message
            JOIN chat_conversations AS chat ON chat.id = message.conversation_id
            WHERE chat.source = 'slack' AND chat.title IS NULL
              AND message.role = 'user' AND NOT message.is_internal
        ), first_messages AS (
            SELECT DISTINCT ON (conversation_id) conversation_id,
                   array_remove(regexp_split_to_array(body, '\s+'), '') AS words
            FROM messages
            WHERE body ~ '\S'
            ORDER BY conversation_id, created_at, id
        )
        UPDATE chat_conversations AS chat
        SET title = rtrim(left(array_to_string(first_messages.words[1:6], ' '), 80))
        FROM first_messages
        WHERE chat.id = first_messages.conversation_id AND chat.title IS NULL
        """
    )


def downgrade() -> None:
    # Druks cannot distinguish these titles from names it saved later.
    pass
