from collections.abc import Collection
from datetime import datetime
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter
from dbos import DBOS
from sqlalchemy import ForeignKey, Index, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship

from druks.accounts.models import Account
from druks.chat.models import Conversation
from druks.core.models import SoftDelete, Uuid7Pk
from druks.exceptions import ValidationError
from druks.models import Base

from .constants import SCHEDULE_NAME_PREFIX


class Schedule(Base, Uuid7Pk, SoftDelete):
    """A tool call that a person asked an agent to make on a cron. DBOS fires each due
    time, and Druks makes the call as the person, from the schedule's conversation."""

    __tablename__ = "schedules"
    __table_args__ = (Index("schedules_account_idx", "account_id", "created_at"),)

    # The account that asked for the schedule. Each call runs as this account. Only it
    # changes the schedule, and only it or an admin stops it.
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    account: Mapped[Account] = relationship(lazy="joined")
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="CASCADE")
    )
    # Where the runs that its calls start report: the chat where the person asked, or
    # the internal conversation of a room.
    conversation: Mapped[Conversation] = relationship(lazy="joined")
    # The tool's name and arguments, as the agent calls it.
    tool: Mapped[str]
    arguments: Mapped[dict] = mapped_column(JSONB)
    # A cron in the account's timezone.
    cron: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    async def get_or_none(cls, session: AsyncSession, schedule_id: str) -> "Schedule | None":
        return await session.scalar(
            select(cls).where(
                cls.id == schedule_id,
                cls.is_active,
                cls.conversation.has(Conversation.is_active),
            )
        )

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        account: Account,
        conversation_id: str,
        tool: str,
        arguments: dict,
        cron: str,
        tool_names: Collection[str],
    ) -> "Schedule":
        cls._check_tool(tool, tool_names)
        cls._check_cron(cron)
        if not (await Conversation.get_locked(session, conversation_id)).is_active:
            raise ValidationError(
                "The conversation was deleted. Create a schedule in another chat."
            )
        schedule = cls(
            account=account,
            conversation_id=conversation_id,
            tool=tool,
            arguments=arguments,
            cron=cron,
        )
        session.add(schedule)
        await session.flush()
        return schedule

    def change(self, *, tool: str, arguments: dict, cron: str, tool_names: Collection[str]) -> None:
        """Set the tool, its arguments and the cron."""
        self._check_tool(tool, tool_names)
        self._check_cron(cron)
        self.tool = tool
        self.arguments = arguments
        self.cron = cron

    @staticmethod
    def _check_tool(tool: str, tool_names: Collection[str]) -> None:
        """The tool must be one of ``tool_names``."""
        if tool not in tool_names:
            raise ValidationError(f"No tool is named '{tool}'. Choose one of your tools.")

    @staticmethod
    def _check_cron(cron: str) -> None:
        """The cron must have five fields and a due time."""
        # DBOS reads a sixth field as seconds at the start, croniter as seconds at the end.
        if len(cron.split()) != 5 or not croniter.is_valid(cron):
            raise ValidationError(
                f"'{cron}' is not a cron. Write five fields, such as '0 9 * * 1'."
            )
        try:
            croniter(cron).get_next(datetime)
        except CroniterBadDateError as error:
            raise ValidationError(
                f"'{cron}' never comes due. Write a date that exists, such as '0 9 28 2 *'."
            ) from error

    @classmethod
    async def list_for_account(
        cls, session: AsyncSession, account_id: str, *, for_update: bool = False
    ) -> list["Schedule"]:
        statement = (
            select(cls)
            .where(
                cls.account_id == account_id,
                cls.is_active,
                cls.conversation.has(Conversation.is_active),
            )
            .order_by(cls.created_at.desc(), cls.id.desc())
        )
        if for_update:
            statement = statement.with_for_update(of=cls)
        return list(await session.scalars(statement))

    @classmethod
    async def list_for_tools(
        cls, session: AsyncSession, tools: list[str], *, row_ids: list[int] | None = None
    ) -> list["Schedule"]:
        """The schedules of every account that call one of ``tools``, newest first. With
        ``row_ids``, only those whose arguments name one of those rows."""
        statement = (
            select(cls)
            .where(cls.tool.in_(tools), cls.is_active, cls.conversation.has(Conversation.is_active))
            .order_by(cls.created_at.desc(), cls.id.desc())
        )
        if row_ids:
            statement = statement.where(cls.arguments["row_id"].as_integer().in_(row_ids))
        return list(await session.scalars(statement))

    @classmethod
    async def get_for_account(
        cls, session: AsyncSession, schedule_id: str, account_id: str, *, for_update: bool = False
    ) -> "Schedule | None":
        statement = select(cls).where(
            cls.id == schedule_id,
            cls.account_id == account_id,
            cls.is_active,
            cls.conversation.has(Conversation.is_active),
        )
        if for_update:
            statement = statement.with_for_update(of=cls)
        return await session.scalar(statement)

    @classmethod
    async def list_for_agent(cls, session: AsyncSession, agent_id: str) -> list["Schedule"]:
        """The schedules that report in the agent's conversations, newest first."""
        return list(
            await session.scalars(
                select(cls)
                .join(Conversation, Conversation.id == cls.conversation_id)
                .where(
                    Conversation.agent_id == agent_id,
                    Conversation.is_active,
                    cls.is_active,
                )
                .order_by(cls.created_at.desc(), cls.id.desc())
            )
        )

    async def delete(self) -> None:
        """Mark the schedule deleted and remove its DBOS schedule. The row stays."""
        session = self.session
        await session.execute(select(Schedule.id).where(Schedule.id == self.id).with_for_update())
        await DBOS.delete_schedule_async(self.schedule_name)
        self.deleted_at = Base.utc_now()
        await session.flush()

    @staticmethod
    async def list_enabled(schedules: list["Schedule"]) -> dict[str, bool]:
        """Whether each schedule is active in DBOS, keyed by its DBOS name."""
        states = {}
        if schedules:
            states = {
                schedule["schedule_name"]: schedule["status"] == "ACTIVE"
                for schedule in await DBOS.list_schedules_async(
                    schedule_name_prefix=[schedule.schedule_name for schedule in schedules]
                )
            }
        return {
            schedule.schedule_name: states.get(schedule.schedule_name, False)
            for schedule in schedules
        }

    @property
    def schedule_name(self) -> str:
        """The name of the DBOS schedule that fires this schedule's due times."""
        return f"{SCHEDULE_NAME_PREFIX}{self.id}"

    @property
    def next_run_at(self) -> datetime:
        """When the schedule calls its tool next, in the account's timezone."""
        return croniter(
            self.cron, Base.utc_now().astimezone(ZoneInfo(self.account.local_timezone))
        ).get_next(datetime)
