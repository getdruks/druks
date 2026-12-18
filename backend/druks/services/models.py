import logging
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, ForeignKey, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from druks.models import Base
from druks.redis import get_client

from .constants import SERVICE_FACTS_BACKOFF_KEY, SERVICE_FACTS_BACKOFF_SECONDS, SERVICE_FACTS_TTL

if TYPE_CHECKING:
    from .base import Connection

logger = logging.getLogger(__name__)


class ServiceFacts(Base):
    """What a service read from its provider through one vault row: a person's sign-in,
    or the service's own card. ``Service.get_facts`` decides what the facts are, each under
    the words that an agent reads. Druks reads them again when they are a day old, and
    after someone connects the row again."""

    __tablename__ = "service_facts"

    secret_id: Mapped[str] = mapped_column(
        ForeignKey("vault.id", ondelete="CASCADE"), primary_key=True
    )
    # JSON, not JSONB: JSONB orders the keys by their length, and the order is the service's.
    facts: Mapped[dict] = mapped_column(JSON)
    fetched_at: Mapped[datetime]

    @classmethod
    async def get_for_connection(
        cls, session: AsyncSession, connection: "Connection"
    ) -> "ServiceFacts | None":
        """The facts that ``connection`` sees. Druks reads them from the provider first
        when it has none, or when they are older than ``SERVICE_FACTS_TTL``. A read that
        fails keeps the old facts and their time, and the calls on the row read nothing for
        ``SERVICE_FACTS_BACKOFF_SECONDS``. None when the service has no facts."""
        row = await session.get(cls, connection.id)
        if row and row.fetched_at > Base.utc_now() - SERVICE_FACTS_TTL:
            return row
        backoff_key = SERVICE_FACTS_BACKOFF_KEY.format(secret=connection.id)
        if await get_client().exists(backoff_key):
            return row
        try:
            facts = await connection.service.get_facts(connection)
        except Exception as error:  # noqa: BLE001 — a read of facts never stops a call
            # The message of a provider's error can quote a header, and so a token.
            logger.warning(
                "Druks could not read the facts of %s: %s",
                connection.service.slug,
                type(error).__name__,
            )
            await get_client().set(backoff_key, "1", ex=SERVICE_FACTS_BACKOFF_SECONDS)
            return row
        if facts:
            fetched_at = Base.utc_now()
            # Two calls on the same connection can read at once. The last read stays.
            await session.execute(
                insert(cls)
                .values(secret_id=connection.id, facts=facts, fetched_at=fetched_at)
                .on_conflict_do_update(
                    index_elements=["secret_id"],
                    set_={"facts": facts, "fetched_at": fetched_at},
                )
            )
            return await session.get(cls, connection.id, populate_existing=True)
        return row

    @classmethod
    async def list_for_secrets(
        cls, session: AsyncSession, secret_ids: Sequence[str]
    ) -> list["ServiceFacts"]:
        return list(await session.scalars(select(cls).where(cls.secret_id.in_(secret_ids))))

    @classmethod
    async def delete_for_secret(cls, session: AsyncSession, secret_id: str) -> None:
        """Forget what the service read through the vault row ``secret_id``. A row that
        someone connects again can reach other teams or repositories, so the next call
        reads the facts again, also after a read that failed."""
        await session.execute(delete(cls).where(cls.secret_id == secret_id))
        await get_client().delete(SERVICE_FACTS_BACKOFF_KEY.format(secret=secret_id))
