from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from druks.models import Base


class WatcherPosition(Base):
    """Where the script of a Watcher file stopped for one vault row: a sign-in that it
    polls, or the card of the service that it polls. The script decides what a position
    is, and Druks only gives it back at the next tick. ``run_id`` names the run that wrote
    the position, so a run writes only over the position that it read."""

    # No App file table takes a name with no underscore.
    __tablename__ = "watchers"

    name: Mapped[str] = mapped_column(primary_key=True)
    secret_id: Mapped[str] = mapped_column(
        ForeignKey("vault.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[Any] = mapped_column(JSONB(none_as_null=True), nullable=True)
    run_id: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(default=Base.utc_now, onupdate=Base.utc_now)
