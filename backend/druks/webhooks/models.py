from datetime import datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from druks.models import Base


class WebhookDelivery(Base):
    """A delivery that Druks accepted, under the key that stays the same when its provider
    sends it again."""

    __tablename__ = "webhook_deliveries"

    provider: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    received_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    async def accept(cls, session: AsyncSession, provider: str, key: str) -> bool:
        """Add the delivery in the transaction of ``session``, and say whether it is new. When
        another transaction adds the same one, this waits for its end: the delivery is new
        only if that transaction rolls back."""
        added = insert(cls).values(provider=provider, key=key).on_conflict_do_nothing()
        return bool(await session.scalar(added.returning(cls.key)))

    @classmethod
    async def prune_older_than(cls, session: AsyncSession, *, days: int) -> None:
        cutoff = Base.utc_now() - timedelta(days=days)
        await session.execute(delete(cls).where(cls.received_at < cutoff))
