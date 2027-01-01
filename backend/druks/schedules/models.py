from collections.abc import Collection, Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter
from dbos import DBOS
from sqlalchemy import CTE, ForeignKey, Index, and_, cast, func, literal, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship

from druks.accounts.models import Account
from druks.api.exceptions import InvalidToolArguments
from druks.chat.models import Conversation
from druks.core.models import SoftDelete, Uuid7Pk
from druks.durable.dbos_state import event_expression, workflow_status
from druks.durable.engine import get_dbos_client
from druks.durable.models import AgentCall, Run
from druks.exceptions import ValidationError
from druks.mcp.inbound import check_arguments
from druks.models import Base

from .constants import SCHEDULE_NAME_PREFIX, SKIPPED_CALLS_EVENT, SKIPPED_STATE


class Schedule(Base, Uuid7Pk, SoftDelete):
    """A tool call that a person asked an agent to make on a cron, once or once for each
    item of ``for_each``. DBOS fires each due time, and Druks makes the calls as the person,
    from the schedule's conversation."""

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
    # Each item holds the arguments of one call that differ from the other calls.
    for_each: Mapped[list[dict]] = mapped_column(JSONB, default=list, server_default="[]")
    # A cron in the account's timezone.
    cron: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    async def get_or_none(cls, session: AsyncSession, schedule_id: str) -> "Schedule | None":
        return await session.scalar(
            select(cls).where(
                cls.id == schedule_id,
                cls.is_active,
                cls.conversation.has(and_(Conversation.is_active, Conversation.in_current_scope())),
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
        for_each: Sequence[dict] = (),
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
            for_each=list(for_each),
            cron=cron,
        )
        session.add(schedule)
        await session.flush()
        return schedule

    def change(
        self,
        *,
        tool: str,
        arguments: dict,
        for_each: list[dict],
        cron: str,
        tool_names: Collection[str],
    ) -> None:
        """Set the tool, its arguments, its items and the cron."""
        self._check_tool(tool, tool_names)
        self._check_cron(cron)
        self.tool = tool
        self.arguments = arguments
        self.for_each = for_each
        self.cron = cron

    def check_calls(self, parameters: dict) -> None:
        """Refuse a call whose arguments the tool refuses, so that a mistake shows now
        and not at the due time. ``parameters`` is the input schema of the tool."""
        if len(self.items) > 100:
            raise ValidationError("The list is too long. Give at most 100 items.")
        for index, item in enumerate(self.items):
            if item in self.items[:index]:
                raise ValidationError(f"Item {index + 1} repeats an earlier item. Remove it.")
            try:
                check_arguments(self.tool, parameters, self.get_arguments(item))
            except InvalidToolArguments as error:
                raise ValidationError(f"Call {index + 1}: {error}") from error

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
                cls.conversation.has(and_(Conversation.is_active, Conversation.in_current_scope())),
            )
            .order_by(cls.created_at.desc(), cls.id.desc())
        )
        if for_update:
            statement = statement.with_for_update(of=cls)
        return list(await session.scalars(statement))

    @classmethod
    async def get_for_account(
        cls, session: AsyncSession, schedule_id: str, account_id: str, *, for_update: bool = False
    ) -> "Schedule | None":
        statement = select(cls).where(
            cls.id == schedule_id,
            cls.account_id == account_id,
            cls.is_active,
            cls.conversation.has(and_(Conversation.is_active, Conversation.in_current_scope())),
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

    @classmethod
    async def _select_results(cls, account: Account, schedules: list["Schedule"]) -> CTE:
        """What came of each call of ``schedules`` that ``account`` sees: a run, or the
        reason that Druks skipped it."""
        schedule_ids = [schedule.id for schedule in schedules]
        last_error = (
            select(AgentCall.last_error)
            .where(AgentCall.run_id == Run.id)
            .order_by(AgentCall.created_at.desc(), AgentCall.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        runs = select(
            Run.schedule_id,
            Run.schedule_item,
            Run.id,
            Run.created_at,
            Run.kind,
            Run.state.label("state"),
            func.coalesce(Run.failure, last_error).label("reason"),
        ).where(
            Run.schedule_id.in_(schedule_ids),
            Run.kind.in_(await account.list_workflow_names()),
            Run.is_visible_to(account),
        )
        # A skip has no run with access rules. Only the owner sees the refusal.
        due_time = workflow_status.c
        skipped = (
            select(
                cls.id.label("schedule_id"),
                due_time.workflow_uuid,
                due_time.created_at,
                func.jsonb_array_elements(
                    cast(event_expression(due_time.workflow_uuid, SKIPPED_CALLS_EVENT), JSONB),
                    type_=JSONB,
                ).label("call"),
            )
            .select_from(cls)
            .join(workflow_status, due_time.schedule_name == SCHEDULE_NAME_PREFIX + cls.id)
            # A due time with a skipped call fails, so only a failed one has the event.
            .where(
                cls.id.in_(schedule_ids), cls.account_id == account.id, due_time.status == "ERROR"
            )
            .subquery()
        )
        skips = select(
            skipped.c.schedule_id,
            func.nullif(skipped.c.call["item"], cast(literal("null"), JSONB)),
            skipped.c.workflow_uuid,
            func.to_timestamp(skipped.c.created_at / 1000.0),
            literal(None),
            literal(SKIPPED_STATE),
            skipped.c.call["reason"].astext,
        )
        return runs.union_all(skips).cte()

    @classmethod
    async def list_latest_results(
        cls, session: AsyncSession, account: Account, schedules: list["Schedule"]
    ) -> list[dict]:
        """The newest result of each item of ``schedules`` that ``account`` sees."""
        results = await cls._select_results(account, schedules)
        item = (results.c.schedule_id, results.c.schedule_item)
        latest = await session.execute(
            select(results)
            .distinct(*item)
            .order_by(*item, results.c.created_at.desc(), results.c.id.desc())
        )
        return [dict(result) for result in latest.mappings()]

    async def list_item_results(
        self,
        session: AsyncSession,
        account: Account,
        item: dict | None,
        *,
        limit: int,
        before: str | None,
    ) -> list[dict]:
        """The results of one item that ``account`` sees, newest first. ``before`` is the id
        of a result, and excludes it and the newer ones."""
        results = await self._select_results(account, [self])
        statement = (
            select(results)
            .where(results.c.schedule_item.is_not_distinct_from(item))
            .order_by(results.c.created_at.desc(), results.c.id.desc())
            .limit(limit)
        )
        if before:
            created_at = (
                select(results.c.created_at)
                .where(results.c.id == before)
                .limit(1)
                .scalar_subquery()
            )
            statement = statement.where(
                tuple_(results.c.created_at, results.c.id) < tuple_(created_at, before)
            )
        return [dict(result) for result in (await session.execute(statement)).mappings()]

    async def delete(self) -> None:
        """Mark the schedule deleted and remove its DBOS schedule. The row stays."""
        session = self.session
        await session.execute(select(Schedule.id).where(Schedule.id == self.id).with_for_update())
        # The client also works in a command, where DBOS does not run.
        await get_dbos_client().delete_schedule_async(self.schedule_name)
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
    def items(self) -> list[dict | None]:
        """The item of each call. A schedule with no list makes one call, with no item."""
        return self.for_each or [None]

    def get_arguments(self, item: dict | None) -> dict:
        """The arguments of the call for ``item``."""
        return {**self.arguments, **(item or {})}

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
