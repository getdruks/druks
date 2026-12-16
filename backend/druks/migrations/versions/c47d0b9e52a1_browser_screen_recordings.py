"""Store the screen recording of each browser step, and where the step clicked."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c47d0b9e52a1"
down_revision = "59a7d8ec1453"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("browser_entries_recording_id_at_idx", "browser_entries")
    op.drop_index("browser_entries_picture_key", "browser_entries")
    op.alter_column("browser_entries", "at", new_column_name="started_at")
    op.alter_column("browser_entries", "picture", new_column_name="screenshot")
    op.create_index(
        "browser_entries_recording_id_started_at_idx",
        "browser_entries",
        ["recording_id", "started_at"],
    )
    op.create_index(
        "browser_entries_screenshot_key", "browser_entries", ["screenshot"], unique=True
    )
    op.add_column(
        "browser_entries",
        sa.Column("screen_recording", sa.String(), sa.ForeignKey("files.id", ondelete="RESTRICT")),
    )
    op.add_column("browser_entries", sa.Column("screen_recording_duration", sa.Float()))
    op.add_column("browser_entries", sa.Column("click", postgresql.JSONB(none_as_null=True)))
    op.create_index(
        "browser_entries_screen_recording_key", "browser_entries", ["screen_recording"], unique=True
    )
    op.drop_constraint("browser_entries_content_check", "browser_entries")
    op.create_check_constraint(
        "browser_entries_content_check",
        "browser_entries",
        "num_nonnulls(screenshot, step, screen_recording) >= 1",
    )


def downgrade() -> None:
    op.execute(
        "UPDATE files SET deleted_at = now() "
        "WHERE id IN (SELECT screen_recording FROM browser_entries)"
    )
    op.execute("DELETE FROM browser_entries WHERE num_nonnulls(screenshot, step) = 0")
    op.drop_constraint("browser_entries_content_check", "browser_entries")
    op.create_check_constraint(
        "browser_entries_content_check", "browser_entries", "num_nonnulls(screenshot, step) >= 1"
    )
    op.drop_index("browser_entries_screen_recording_key", "browser_entries")
    op.drop_column("browser_entries", "click")
    op.drop_column("browser_entries", "screen_recording_duration")
    op.drop_column("browser_entries", "screen_recording")
    op.drop_index("browser_entries_screenshot_key", "browser_entries")
    op.drop_index("browser_entries_recording_id_started_at_idx", "browser_entries")
    op.alter_column("browser_entries", "screenshot", new_column_name="picture")
    op.alter_column("browser_entries", "started_at", new_column_name="at")
    op.create_index("browser_entries_picture_key", "browser_entries", ["picture"], unique=True)
    op.create_index(
        "browser_entries_recording_id_at_idx", "browser_entries", ["recording_id", "at"]
    )
