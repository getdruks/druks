from datetime import UTC, datetime, timedelta

from sqlalchemy import JSON, DateTime, Identity, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from druks.core.models import Uuid7Pk


class AppsBase(DeclarativeBase):
    """The tables that Druks keeps in the apps database. Their metadata is apart from that
    of ``druks.models.Base``, whose tables the migrations of core make."""


class Receipt(AppsBase):
    """The result of a step that ran, or the answer to a webhook delivery or an event, so
    that a repeated call does not run it again."""

    __tablename__ = "druks_receipts"

    run_id: Mapped[str] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    # JSONB refuses a text with a null character, and the step would then run at each call.
    result: Mapped[object] = mapped_column(JSON)
    # When core deletes it. None for a step, which a run can need for as long as it lives.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @classmethod
    async def get_for_request(cls, session: AsyncSession, request_id: str) -> "Receipt | None":
        """The receipt of a webhook delivery or an event. Such a request is no run: its own id
        is the ``run_id``, and its one receipt has the position 0."""
        return await session.get(cls, (request_id, 0))

    @classmethod
    def make_for_request(
        cls, request_id: str, *, name: str, result: object, lifetime: timedelta
    ) -> "Receipt":
        """The receipt that ``get_for_request`` finds, until core deletes it after ``lifetime``."""
        return cls(
            run_id=request_id,
            position=0,
            name=name,
            result=result,
            expires_at=datetime.now(UTC) + lifetime,
        )


class Action(Uuid7Pk, AppsBase):
    """What the code of the app server wants from core. The app server saves it with the write
    that causes it, and core deletes it when it is done."""

    __tablename__ = "druks_actions"

    position: Mapped[int] = mapped_column(Identity(), index=True)
    # The run or the request that made it.
    call_id: Mapped[str] = mapped_column(index=True)
    # The app of the call. None for a Workflow file.
    app: Mapped[str | None]
    # None for a webhook, which no account calls.
    account_id: Mapped[str | None]
    # The webhook delivery of the call. A run that core then starts runs as its person.
    delivery: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    # For an action of a subscriber: when its event was published, its ``Cause``, and its
    # number.
    event: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    op: Mapped[str]
    name: Mapped[str]
    fields: Mapped[dict] = mapped_column(JSON)
    # Core compares it with the start of a run, so it keeps its microseconds.
    saved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    # How often core tried it and failed.
    tries: Mapped[int] = mapped_column(default=0)

    @classmethod
    async def list_for_call(cls, session: AsyncSession, call_id: str) -> list["Action"]:
        """The actions of the call that core did not do yet, in their order."""
        return list(
            await session.scalars(select(cls).where(cls.call_id == call_id).order_by(cls.position))
        )

    @classmethod
    async def list_saved_before(cls, session: AsyncSession, moment: datetime) -> list["Action"]:
        return list(
            await session.scalars(select(cls).where(cls.saved_at < moment).order_by(cls.position))
        )

    def dump(self) -> dict:
        """The action as core takes it, from the app server and from the table."""
        return {
            "id": self.id,
            "call_id": self.call_id,
            "app": self.app,
            "account_id": self.account_id,
            "delivery": self.delivery,
            "event": self.event,
            "op": self.op,
            "name": self.name,
            "fields": self.fields,
            "saved_at": self.saved_at.isoformat(),
            "tries": self.tries,
        }
