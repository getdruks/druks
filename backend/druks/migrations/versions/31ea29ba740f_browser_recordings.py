"""Store the pictures and steps of each browser that an agent uses."""

import sqlalchemy as sa
from alembic import op

revision = "31ea29ba740f"
down_revision = "44b8ada3c793"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "browser_recordings",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("site", sa.String(), nullable=False),
        sa.Column("browser_key", sa.String(), nullable=False),
        sa.Column("profile_id", sa.String(), sa.ForeignKey("browser_profiles.id")),
        sa.Column(
            "conversation_id",
            sa.String(),
            sa.ForeignKey("chat_conversations.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "agent_call_id", sa.String(), sa.ForeignKey("agent_calls.id", ondelete="SET NULL")
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_step_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("browser_recordings_last_step_at_idx", "browser_recordings", ["last_step_at"])
    op.create_index(
        "browser_recordings_conversation_id_idx", "browser_recordings", ["conversation_id"]
    )
    op.create_index("browser_recordings_agent_call_id_idx", "browser_recordings", ["agent_call_id"])
    op.create_table(
        "browser_entries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "recording_id",
            sa.String(),
            sa.ForeignKey("browser_recordings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("picture", sa.String(), sa.ForeignKey("files.id", ondelete="RESTRICT")),
        sa.Column("step", sa.String()),
        sa.Column("address", sa.String()),
        sa.CheckConstraint("num_nonnulls(picture, step) >= 1", name="browser_entries_content_check"),
    )
    op.create_index(
        "browser_entries_recording_id_at_idx", "browser_entries", ["recording_id", "at"]
    )
    op.create_index("browser_entries_picture_key", "browser_entries", ["picture"], unique=True)


def downgrade() -> None:
    op.execute(
        "UPDATE files SET deleted_at = now() WHERE id IN (SELECT picture FROM browser_entries)"
    )
    op.drop_table("browser_entries")
    op.drop_table("browser_recordings")
