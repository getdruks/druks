"""Each choice of a question that a web reply keeps is an object with a label and a
description, so the web chat reads one shape and shows a choice with its description."""

from alembic import op

revision = "3fe77df7738d"
down_revision = "d4e7a1c95b63"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE chat_messages SET question = jsonb_set(question, '{choices}', ("
        "SELECT jsonb_agg(jsonb_build_object('label', choice, 'description', '') "
        "ORDER BY position) "
        "FROM jsonb_array_elements_text(question -> 'choices') "
        "WITH ORDINALITY AS listed(choice, position))) "
        "WHERE jsonb_typeof(question -> 'choices' -> 0) = 'string'"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE chat_messages SET question = jsonb_set(question, '{choices}', ("
        "SELECT jsonb_agg(choice -> 'label' ORDER BY position) "
        "FROM jsonb_array_elements(question -> 'choices') "
        "WITH ORDINALITY AS listed(choice, position))) "
        "WHERE jsonb_typeof(question -> 'choices' -> 0) = 'object'"
    )
