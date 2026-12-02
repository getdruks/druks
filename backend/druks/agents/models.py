from collections.abc import Sequence
from datetime import datetime
from typing import Self

import sqlalchemy
from sqlalchemy import ForeignKey, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents.constants import PICTURE_CONTENT_TYPES
from druks.chat.constants import CANCEL_TURNS_WORKFLOW
from druks.chat.enums import MessageRole, MessageState
from druks.chat.models import Conversation, Message
from druks.core.models import Uuid7Pk
from druks.durable.constants import TASK_QUEUE
from druks.durable.engine import enqueue_in_transaction
from druks.durable.enums import ACTIVE_STATES, RunState, WorkflowEvent
from druks.durable.models import AgentCall, Run
from druks.events.models import Event
from druks.exceptions import ObjectNotFound, PermissionDenied, ValidationError
from druks.files import File, FileField
from druks.files.models import FileRecord
from druks.harnesses.config import AgentConfig, build_config, check_config
from druks.harnesses.exceptions import AgentConfigError, HarnessNotConnectedError
from druks.harnesses.providers import provider_label
from druks.harnesses.registry import get_harnesses
from druks.models import Model
from druks.notifications.outbox import close_questions
from druks.schedules.models import Schedule
from druks.settings import get_settings
from druks.skills.models import Skill
from druks.user_settings.models import InstallationSettings


class Agent(Model, Uuid7Pk):
    """An agent a person saves with its own instructions, skills, harness and model.
    Its owner can use it. Everyone can use it when it is public."""

    __tablename__ = "agents"

    deleted_at: Mapped[datetime | None]
    name: Mapped[str]
    description: Mapped[str]
    instructions: Mapped[str]
    skills: Mapped[list[str]] = mapped_column(JSONB)
    harness: Mapped[str]
    model: Mapped[str]
    owner_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    is_private: Mapped[bool]
    # A tag that names no agent in this channel reaches this agent.
    channel_id: Mapped[str | None] = mapped_column(default=None, unique=True)
    # A channel shows the picture on the agent's replies.
    picture: Mapped[File | None] = FileField()

    @classmethod
    async def list_for_account(cls, session: AsyncSession, account: Account) -> list["Agent"]:
        return list(
            await session.scalars(
                select(cls)
                .where(
                    cls.deleted_at.is_(None),
                    sqlalchemy.or_(cls.is_private.is_(False), cls.owner_id == account.id),
                )
                .order_by(cls.name)
            )
        )

    @classmethod
    async def get_for_account(
        cls, session: AsyncSession, agent_id: str, account: Account
    ) -> "Agent":
        agent = await session.scalar(
            select(cls).where(
                cls.id == agent_id,
                cls.deleted_at.is_(None),
                sqlalchemy.or_(
                    account.is_admin, cls.is_private.is_(False), cls.owner_id == account.id
                ),
            )
        )
        if agent:
            return agent
        raise ObjectNotFound("agent", {"id": agent_id})

    @classmethod
    async def get_for_name(cls, session: AsyncSession, name: str) -> "Agent | None":
        """The agent with this name in any case."""
        return await session.scalar(
            select(cls).where(
                cls.deleted_at.is_(None),
                sqlalchemy.func.lower(cls.name) == sqlalchemy.func.lower(name),
            )
        )

    @classmethod
    async def get_for_channel(cls, session: AsyncSession, channel_id: str) -> "Agent | None":
        return await session.scalar(
            select(cls).where(cls.deleted_at.is_(None), cls.channel_id == channel_id)
        )

    @classmethod
    async def lookup(cls, session: AsyncSession, text: str) -> "Agent | None":
        """The agent whose whole name starts the text, in any case. The longest such
        name wins: "Security engineer" over "Security"."""
        lower_text = sqlalchemy.func.lower(text)
        lower_name = sqlalchemy.func.lower(cls.name)
        # Both sides lower in Postgres: Python lowers "İ" to two characters, Postgres
        # to one, so a mix would never match.
        next_character = sqlalchemy.func.substr(
            lower_text, sqlalchemy.func.length(lower_name) + 1, 1
        )
        return await session.scalar(
            select(cls)
            .where(
                cls.deleted_at.is_(None),
                sqlalchemy.func.starts_with(lower_text, lower_name),
                # "Security engineers" does not name "Security engineer".
                next_character.op("!~")("[[:alnum:]]"),
            )
            .order_by(sqlalchemy.func.length(cls.name).desc())
            .limit(1)
        )

    @classmethod
    def _select_matching(cls, fields: dict[str, object]) -> sqlalchemy.Select[tuple[Self]]:
        return super()._select_matching(fields).where(cls.deleted_at.is_(None))

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        owner: Account,
        name: str,
        description: str,
        instructions: str,
        skills: list[str],
        harness: str,
        model: str,
        is_private: bool,
        channel_id: str | None = None,
        picture: str | None = None,
    ) -> "Agent":
        if await cls.get_for_name(session, name):
            raise ValidationError(f"An agent named {name!r} already exists.")
        await cls._check_harness(session, harness, model, is_private)
        agent = cls(
            name=name,
            description=description,
            instructions=instructions,
            skills=await cls._get_skills(session, skills),
            harness=harness,
            model=model,
            owner_id=owner.id,
            is_private=is_private,
        )
        await agent.set_channel(session, editor=owner, channel_id=channel_id)
        await agent.set_picture(session, editor=owner, picture=picture)
        session.add(agent)
        await session.flush()
        return agent

    async def replace(
        self,
        session: AsyncSession,
        *,
        editor: Account,
        owner_id: str,
        name: str,
        description: str,
        instructions: str,
        skills: list[str],
        harness: str,
        model: str,
        is_private: bool,
        channel_id: str | None,
        picture: str | None,
    ) -> None:
        """Set every field. Making an agent private removes its channel and stops other
        accounts' schedules. Only an admin assigns an owner or a channel."""
        if not await session.scalar(
            select(Agent.id)
            .where(Agent.id == self.id, Agent.deleted_at.is_(None))
            .with_for_update()
        ):
            raise ObjectNotFound("agent", {"id": self.id})
        if owner_id != self.owner_id:
            if not editor.is_admin:
                raise PermissionDenied("Only an admin can change an agent's owner.")
            if not await session.scalar(
                select(Account).where(Account.id == owner_id, Account.kind == AccountKind.OPERATOR)
            ):
                raise ValidationError(f"Account {owner_id!r} is not an operator account.")
        becomes_private = not self.is_private and is_private
        if becomes_private:
            channel_id = None
        else:
            self.is_private = is_private
            await self.set_channel(session, editor=editor, channel_id=channel_id)
        other = await Agent.get_for_name(session, name)
        if other and other.id != self.id:
            raise ValidationError(f"An agent named {name!r} already exists.")
        await self._check_harness(session, harness, model, is_private)
        await self.set_picture(session, editor=editor, picture=picture)
        self.owner_id = owner_id
        self.name = name
        self.description = description
        self.instructions = instructions
        self.skills = await self._get_skills(session, skills)
        self.harness = harness
        self.model = model
        self.is_private = is_private
        self.channel_id = channel_id
        if becomes_private:
            for schedule in await Schedule.list_for_agent(session, self.id):
                if schedule.account_id != owner_id:
                    await schedule.stop(session)
        await session.flush()

    async def set_channel(
        self, session: AsyncSession, *, editor: Account, channel_id: str | None
    ) -> None:
        if channel_id != self.channel_id and not editor.is_admin:
            raise PermissionDenied("Only an admin can change an agent's channel.")
        if channel_id:
            if self.is_private:
                raise ValidationError("Only an agent for Everyone can have a Slack channel.")
            other = await Agent.get_for_channel(session, channel_id)
            if other and other.id != self.id:
                raise ValidationError(f"The channel already belongs to {other.name!r}.")
        self.channel_id = channel_id

    async def set_picture(
        self, session: AsyncSession, *, editor: Account, picture: str | None
    ) -> None:
        if picture and picture != (self.picture and self.picture.id):
            record = await session.get(FileRecord, picture)
            # The picture gets a public address, so it must be a file the editor uploaded.
            if not record or record.deleted_at or record.uploaded_by != editor.id:
                raise ValidationError(f"File {picture!r} is not a file you uploaded.")
            if record.content_type not in PICTURE_CONTENT_TYPES:
                raise ValidationError(
                    f"{record.name} is not a png, jpg or gif image. Choose one of these types."
                )
            self.picture = File(
                id=record.id, name=record.name, size=record.size, content_type=record.content_type
            )
        elif not picture:
            self.picture = None

    async def delete(self) -> None:
        session = self.session
        # Lock agent, chats, messages, questions, then schedules (newest first) to
        # agree with chat replies and schedule changes and prevent deadlocks.
        if not await session.scalar(
            select(Agent.id)
            .where(Agent.id == self.id, Agent.deleted_at.is_(None))
            .with_for_update()
        ):
            raise ObjectNotFound("agent", {"id": self.id})
        conversations = list(
            await session.scalars(
                select(Conversation).where(
                    Conversation.agent_id == self.id, Conversation.deleted_at.is_(None)
                )
            )
        )
        self.deleted_at = self.utc_now()
        self.channel_id = None
        for conversation in conversations:
            conversation.deleted_at = self.deleted_at
        # Marking the chats waits for admitted run starts to commit before the run read.
        await session.flush()
        for conversation in conversations:
            await session.execute(
                sqlalchemy.update(Message)
                .where(
                    Message.conversation_id == conversation.id,
                    Message.state.in_((MessageState.PENDING, MessageState.DEFERRED)),
                )
                .values(state=MessageState.CANCELLED)
            )
            await close_questions(session, conversation.id)
            await enqueue_in_transaction(
                session,
                {
                    "workflow_name": CANCEL_TURNS_WORKFLOW,
                    "queue_name": TASK_QUEUE,
                    "workflow_id": f"{CANCEL_TURNS_WORKFLOW}:{conversation.id}",
                },
                conversation.id,
            )
        for schedule in await session.scalars(
            select(Schedule)
            .where(
                Schedule.conversation_id.in_([conversation.id for conversation in conversations]),
                Schedule.deleted_at.is_(None),
            )
            .order_by(Schedule.created_at.desc(), Schedule.id.desc())
        ):
            await schedule.stop(session)
        for run in await session.scalars(
            select(Run).where(
                Run.conversation_id.in_([conversation.id for conversation in conversations]),
                Run.state.in_(ACTIVE_STATES),
            )
        ):
            subject = await run.get_subject()
            # cancel() expires this computed column, so read it before the flush.
            key = run.subject_key
            await run.cancel(failure="The agent was deleted.")
            if subject:
                await Event.emit(
                    session,
                    type=WorkflowEvent.CANCELLED,
                    subject=subject,
                    key=key,
                    run=run.id,
                    kind=run.kind,
                    facts={"failure": "The agent was deleted."},
                    app=run.workflow.app if run.workflow else None,
                )

    async def get_payer(self, session: AsyncSession) -> dict:
        await self._check_harness(session, self.harness, self.model, self.is_private)
        config = await self.get_config(session)
        return {
            "billing": config.billing,
            "provider_label": await provider_label(session, self.model.partition("/")[0]),
            "account": (
                await session.get(Account, config.charged_account_id)
                if config.charged_account_id
                else None
            ),
        }

    async def get_usage(self, session: AsyncSession, account: Account) -> dict:
        counts = (
            await session.execute(
                select(
                    func.count().filter(Run.state == RunState.RUNNING).label("running"),
                    func.count().filter(Run.state == RunState.PARKED).label("waiting"),
                    func.count().filter(Run.needs_answer_from(account)).label("waiting_for_you"),
                ).where(
                    Run.conversation_id.in_(
                        select(Conversation.id).where(
                            Conversation.agent_id == self.id, Conversation.deleted_at.is_(None)
                        )
                    ),
                    Run.state.in_(ACTIVE_STATES),
                )
            )
        ).one()
        return {
            "conversations": list(
                await session.scalars(
                    select(Conversation)
                    .where(Conversation.agent_id == self.id, Conversation.deleted_at.is_(None))
                    .order_by(Conversation.created_at, Conversation.id)
                )
            ),
            "schedules": await Schedule.list_for_agent(session, self.id),
            "runs": counts,
        }

    @classmethod
    async def list_activity(
        cls,
        session: AsyncSession,
        agent_ids: Sequence[str],
        *,
        kinds: Sequence[str],
        since: datetime,
    ) -> dict[str, dict]:
        """Counts and the last ask since ``since``, without conversation content.
        A person asks with a non-internal user message or a run of a usable workflow."""
        runs = (
            select(
                Conversation.agent_id, Run.account_id, Run.created_at, literal(True).label("is_run")
            )
            .join(Conversation, Conversation.id == Run.conversation_id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                Conversation.deleted_at.is_(None),
                Run.kind.in_(kinds),
                Run.created_at >= since,
            )
        )
        messages = (
            select(
                Conversation.agent_id,
                Conversation.account_id,
                Message.created_at,
                literal(False).label("is_run"),
            )
            .join(Message, Message.conversation_id == Conversation.id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                Conversation.deleted_at.is_(None),
                Message.role == MessageRole.USER,
                Message.is_internal.is_(False),
                Message.created_at >= since,
            )
        )
        asks = messages.union_all(runs).subquery()
        costs = await AgentCall.list_agent_costs(session, agent_ids, kinds=kinds, since=since)
        activity = {
            agent_id: {"runs": 0, "people": 0, "last_ask_at": None, "cost_usd": costs[agent_id]}
            for agent_id in agent_ids
        }
        for row in await session.execute(
            select(
                asks.c.agent_id,
                func.count().filter(asks.c.is_run).label("runs"),
                func.count(sqlalchemy.distinct(asks.c.account_id)).label("people"),
                func.max(asks.c.created_at).label("last_ask_at"),
            ).group_by(asks.c.agent_id)
        ):
            activity[row.agent_id].update(
                runs=row.runs, people=row.people, last_ask_at=row.last_ask_at
            )
        return activity

    @property
    def picture_url(self) -> str | None:
        """The address a channel's servers fetch the picture from, with no sign-in."""
        if self.picture:
            return f"{get_settings().urls.webhook_base}/media/{self.picture.id}"
        return None

    async def get_config(self, session: AsyncSession) -> AgentConfig:
        """A private agent runs on its owner's subscription. A public agent runs on the
        install's API key or, without one, on the unattended account's subscription."""
        if self.is_private:
            return await self._build_config(
                session, account_id=self.owner_id, billing="subscription"
            )
        try:
            return await self._build_config(session, account_id=None, billing="api_key")
        except HarnessNotConnectedError as error:
            no_key = error
        try:
            return await self._build_config(session, account_id=None, billing="subscription")
        except AgentConfigError:
            # The API key attempt already checked that the harness runs the model, so a
            # config error here says only that the harness takes no subscription.
            raise no_key from None
        except HarnessNotConnectedError as error:
            label = await provider_label(session, self.model.partition("/")[0])
            raise HarnessNotConnectedError(
                f"add the {label} API key, or connect the unattended account's {label} "
                "subscription, in Settings → Providers."
            ) from error

    async def list_enabled_skills(self, session: AsyncSession) -> list[str]:
        """The picked skills that are still enabled in Settings → Skills."""
        enabled = {skill.name for skill in await Skill.list_enabled(session)}
        return [name for name in self.skills if name in enabled]

    async def _build_config(
        self, session: AsyncSession, *, account_id: str | None, billing: str
    ) -> AgentConfig:
        """The agent's harness and model on this billing, with the installation's other
        execution defaults. No account id means the unattended account."""
        settings = await InstallationSettings.get_or_create(session)
        return await build_config(
            session,
            account_id,
            harness_name=self.harness,
            model=self.model,
            billing=billing,
            effort=settings.default_effort,
            timeout=settings.default_timeout,
            fast_mode=settings.fast_mode,
            # A public agent runs on a subscription that is not the asker's, so it loads no apps.
            include_apps=settings.include_apps and self.is_private,
        )

    @staticmethod
    async def _check_harness(
        session: AsyncSession, harness: str, model: str, is_private: bool
    ) -> None:
        """The harness must run the model, and Chat must run on it. A private agent also
        needs a harness that takes a subscription."""
        harness_class = await check_config(session, harness, model, billing="api_key")
        if not harness_class.adapter_command:
            adapters = ", ".join(
                installed_harness.name
                for installed_harness in get_harnesses()
                if installed_harness.adapter_command
            )
            raise ValidationError(
                f"An agent answers in Chat, and Chat runs on {adapters}. Pick one of them."
            )
        if is_private and "subscription" not in harness_class.billing_options:
            raise ValidationError(
                f"A private agent runs on its owner's subscription, and {harness} runs on an "
                "API key only. Pick another harness, or make the agent public."
            )

    @staticmethod
    async def _get_skills(session: AsyncSession, names: list[str]) -> list[str]:
        """The names, each one time. Each skill must be enabled in Settings → Skills."""
        enabled = {skill.name for skill in await Skill.list_enabled(session)}
        for name in names:
            if name not in enabled:
                raise ValidationError(
                    f"Skill {name!r} is not enabled. Enable it in Settings → Skills."
                )
        return list(dict.fromkeys(names))


sqlalchemy.Index(
    "agents_name_lower_key",
    sqlalchemy.func.lower(Agent.name),
    unique=True,
    postgresql_where=Agent.deleted_at.is_(None),
)
