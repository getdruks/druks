from datetime import datetime

from sqlalchemy import JSON, BigInteger, CheckConstraint, ForeignKey, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from druks.core.models import Uuid7Pk
from druks.models import Base


class Release(Uuid7Pk, Base):
    """One state of what the installation declares. A row never changes."""

    __tablename__ = "releases"

    # What made the release, such as "boot", a start of Druks.
    made_with: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)


class Installation(Base):
    """The one row that says which release the installation runs."""

    __tablename__ = "installation"
    __table_args__ = (CheckConstraint("id = 1", name="installation_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    current_release: Mapped[str | None] = mapped_column(ForeignKey("releases.id"))
    previous_release: Mapped[str | None] = mapped_column(ForeignKey("releases.id"))
    # One more at each move, so that two moves to one release are two moves.
    generation: Mapped[int] = mapped_column(BigInteger, default=0)
    changed_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    async def lock(cls, session: AsyncSession) -> str | None:
        """The current release. No other process moves it before this transaction ends."""
        await session.execute(insert(cls).values(id=1).on_conflict_do_nothing())
        return await session.scalar(select(cls.current_release).with_for_update())

    @classmethod
    async def move(cls, session: AsyncSession, release_id: str, *, parent: str | None) -> bool:
        """Make ``release_id`` the current release, when ``parent`` still is. False when
        another release came first."""
        moved = await session.execute(
            update(cls)
            .where(cls.current_release.is_not_distinct_from(parent))
            .values(
                current_release=release_id,
                previous_release=parent,
                generation=cls.generation + 1,
                changed_at=Base.utc_now(),
            )
        )
        return bool(moved.rowcount)


class CatalogRecord(Base):
    """One record of the catalog of a release, as one build of Druks described it."""

    __tablename__ = "catalog_records"

    release_id: Mapped[str] = mapped_column(
        ForeignKey("releases.id", ondelete="CASCADE"), primary_key=True
    )
    # The build and the druks.toml that the records are of. A process reads only its own.
    stamp: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    # Not JSONB, which sorts the keys. The pages show the events of a workflow in the order of
    # its file.
    record: Mapped[dict] = mapped_column(JSON)
