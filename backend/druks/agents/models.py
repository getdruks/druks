import logging
import re
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Self

import sqlalchemy
from sqlalchemy import (
    ColumnElement,
    ForeignKey,
    Select,
    and_,
    func,
    or_,
    select,
    text,
    union_all,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.hybrid import hybrid_method
from sqlalchemy.orm import Mapped, mapped_column

from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents import constants
from druks.agents.enums import AgentKind, LessonState
from druks.agents.threat_patterns import scan_for_threats
from druks.chat.enums import ConversationKind, MessageRole
from druks.chat.models import Conversation, Message
from druks.core.models import SoftDelete, Uuid7Pk
from druks.durable.dbos_state import event_expression
from druks.durable.enums import ACTIVE_STATES, RunState
from druks.durable.models import AgentCall, Run
from druks.exceptions import ObjectNotFound, PermissionDenied, ValidationError
from druks.files import File, FileField
from druks.files.models import FileRecord
from druks.harnesses.config import AgentConfig, build_config, check_config
from druks.harnesses.exceptions import AgentConfigError, HarnessNotConnectedError
from druks.harnesses.providers import provider_label
from druks.harnesses.registry import get_harness, get_harnesses
from druks.models import Model
from druks.prompts.resolver import render_prompt
from druks.schedules.models import Schedule
from druks.services.sign_ins import list_sign_ins
from druks.settings import get_settings
from druks.skills.models import Skill
from druks.user_settings.models import InstallationSettings

if TYPE_CHECKING:
    from druks.workflows import Workflow

logger = logging.getLogger(__name__)


class Agent(Model, Uuid7Pk, SoftDelete):
    """An agent a person saves with its own instructions, skills, services, harness and model.
    Its owner can use it. Everyone can use it when it is public. A draft is the form of
    the agent editor, kept so that Try it can run it before a save."""

    __tablename__ = "agents"
    __table_args__ = (
        sqlalchemy.CheckConstraint("kind = 'draft' OR slug IS NOT NULL", name="agents_slug_check"),
    )

    kind: Mapped[str] = mapped_column(
        default=AgentKind.PUBLISHED, server_default=text("'published'")
    )
    # The published agent that a draft edits. The draft of a new agent has none.
    published_id: Mapped[str | None] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), default=None
    )
    name: Mapped[str]
    # What the file of a workflow names the agent by. Druks makes it from the name when it
    # creates the agent, and a rename keeps it. A draft has none.
    slug: Mapped[str | None] = mapped_column(default=None)
    description: Mapped[str]
    instructions: Mapped[str]
    skills: Mapped[list[str]] = mapped_column(JSONB)
    # The services and MCP servers that a box of the agent reaches, by the name that
    # ``list_sign_ins`` gives each one. The box holds the sign-ins of the person that
    # the agent works for.
    services: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    harness: Mapped[str]
    model: Mapped[str]
    owner_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    is_private: Mapped[bool]
    # A tag that names no agent in this channel reaches this agent.
    channel_id: Mapped[str | None] = mapped_column(default=None, unique=True)
    # Each person who writes to this public Bot's number talks to this agent.
    number_id: Mapped[str | None] = mapped_column(
        ForeignKey("vault.id", ondelete="RESTRICT"), default=None, unique=True
    )
    # A channel shows the picture on the agent's replies.
    picture: Mapped[File | None] = FileField()

    @property
    def prompt(self) -> str:
        """What the agent reads in every chat and task: its name, its description, then its
        instructions. A preview in the editor can have no name yet."""
        name = f"You are {self.name}." if self.name else ""
        return "\n\n".join(part for part in (name, self.description, self.instructions) if part)

    async def get_prompt(self, lessons: Sequence["Lesson"]) -> str:
        """``prompt`` with the agent's accepted ``lessons`` after its instructions."""
        if not lessons:
            return self.prompt
        block = await render_prompt("chat/_lessons.md", lessons=lessons)
        return f"{self.prompt}\n\n{block.rstrip()}"

    @hybrid_method
    def is_visible_to(self, account: Account) -> bool:
        """Whether the account can see the agent, and so talk to it. Only its owner sees a
        private one."""
        return not self.is_private or self.owner_id == account.id

    @is_visible_to.inplace.expression
    @classmethod
    def _is_visible_to(cls, account: Account) -> ColumnElement[bool]:
        return sqlalchemy.or_(cls.is_private.is_(False), cls.owner_id == account.id)

    @classmethod
    async def list_public(cls, session: AsyncSession) -> list["Agent"]:
        """The agents that a workflow can work as, by name."""
        return list(
            await session.scalars(
                select(cls)
                .where(cls.is_active, cls.kind == AgentKind.PUBLISHED, cls.is_private.is_(False))
                .order_by(cls.name)
            )
        )

    @classmethod
    async def list_for_account(cls, session: AsyncSession, account: Account) -> list["Agent"]:
        return list(
            await session.scalars(
                select(cls)
                .where(
                    cls.is_active,
                    cls.kind == AgentKind.PUBLISHED,
                    cls.is_visible_to(account),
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
                cls.is_active,
                cls.kind == AgentKind.PUBLISHED,
                cls.is_visible_to(account),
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
                cls.is_active,
                cls.kind == AgentKind.PUBLISHED,
                sqlalchemy.func.lower(cls.name) == sqlalchemy.func.lower(name),
            )
        )

    @classmethod
    async def get_for_slug(cls, session: AsyncSession, slug: str) -> "Agent | None":
        return await session.scalar(
            select(cls).where(cls.is_active, cls.kind == AgentKind.PUBLISHED, cls.slug == slug)
        )

    @classmethod
    async def get_for_channel(cls, session: AsyncSession, channel_id: str) -> "Agent | None":
        return await session.scalar(select(cls).where(cls.is_active, cls.channel_id == channel_id))

    @classmethod
    async def lookup(cls, session: AsyncSession, text: str) -> "Agent | None":
        """The agent whose whole name starts the text, in any case. The longest such
        name wins: "Security engineer" over "Security"."""
        lower_text = sqlalchemy.func.lower(text)
        lower_name = sqlalchemy.func.lower(cls.name)
        # Both sides lower in Postgres. Python lowers "İ" to two characters. Postgres lowers
        # it to one. A mix would never match.
        next_character = sqlalchemy.func.substr(
            lower_text, sqlalchemy.func.length(lower_name) + 1, 1
        )
        return await session.scalar(
            select(cls)
            .where(
                cls.is_active,
                cls.kind == AgentKind.PUBLISHED,
                sqlalchemy.func.starts_with(lower_text, lower_name),
                # "Security engineers" does not name "Security engineer".
                next_character.op("!~")("[[:alnum:]]"),
            )
            .order_by(sqlalchemy.func.length(cls.name).desc())
            .limit(1)
        )

    @classmethod
    def _select_matching(cls, fields: dict[str, object]) -> sqlalchemy.Select[tuple[Self]]:
        return super()._select_matching(fields).where(cls.is_active)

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
        services: list[str],
        harness: str,
        model: str,
        is_private: bool,
        channel_id: str | None = None,
        number_id: str | None = None,
        picture: str | None = None,
    ) -> "Agent":
        if await cls.get_for_name(session, name):
            raise ValidationError(f"An agent named {name!r} already exists.")
        # A name with no letter from a to z and no digit gives the slug "agent".
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "agent"
        if await cls.get_for_slug(session, slug):
            raise ValidationError(
                f"The name {name!r} gives the slug {slug!r}, and another agent has that "
                "slug. Give the agent another name."
            )
        await cls.check_harness(session, harness, model)
        agent = cls(
            name=name,
            slug=slug,
            description=description,
            instructions=instructions,
            skills=await cls.get_skills(session, skills),
            services=await cls.get_services(session, owner, services),
            harness=harness,
            model=model,
            owner_id=owner.id,
            is_private=is_private,
        )
        await agent.set_channel(session, editor=owner, channel_id=channel_id)
        await agent.set_number(session, editor=owner, number_id=number_id)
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
        services: list[str],
        harness: str,
        model: str,
        is_private: bool,
        channel_id: str | None,
        number_id: str | None,
        picture: str | None,
    ) -> None:
        """Set every field. Making an agent private removes its channel and its number, and
        stops other accounts' schedules. Only an admin assigns an owner, a channel or a
        number."""
        if not await session.scalar(
            select(Agent.id).where(Agent.id == self.id, Agent.is_active).with_for_update()
        ):
            raise ObjectNotFound("agent", {"id": self.id})
        await self.check_owner(
            session, editor=editor, owner_id=owner_id, current_owner_id=self.owner_id
        )
        becomes_private = not self.is_private and is_private
        if becomes_private:
            channel_id = None
            number_id = None
        else:
            self.is_private = is_private
            await self.set_channel(session, editor=editor, channel_id=channel_id)
            await self.set_number(session, editor=editor, number_id=number_id)
        other = await Agent.get_for_name(session, name)
        if other and other.id != self.id:
            raise ValidationError(f"An agent named {name!r} already exists.")
        await self.check_harness(session, harness, model)
        await self.set_picture(session, editor=editor, picture=picture)
        self.owner_id = owner_id
        self.name = name
        self.description = description
        self.instructions = instructions
        self.skills = await self.get_skills(session, skills)
        self.services = await self.get_services(session, editor, services)
        self.harness = harness
        self.model = model
        self.is_private = is_private
        self.channel_id = channel_id
        self.number_id = number_id
        if becomes_private:
            for schedule in await Schedule.list_for_agent(session, self.id):
                if schedule.account_id != owner_id:
                    await schedule.delete()
        await session.flush()

    @classmethod
    async def get_preview(
        cls, session: AsyncSession, account: Account, agent_id: str, *, for_update: bool = False
    ) -> Conversation | None:
        """The account's preview of a draft. ``agent_id`` names the draft, or the published
        agent that the draft edits."""
        statement = (
            select(Conversation)
            .where(
                Conversation.account_id == account.id,
                Conversation.kind == ConversationKind.PREVIEW,
                Conversation.is_active,
                Conversation.agent_id.in_(
                    select(cls.id).where(
                        cls.kind == AgentKind.DRAFT,
                        cls.is_active,
                        sqlalchemy.or_(cls.id == agent_id, cls.published_id == agent_id),
                    )
                ),
            )
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
            .limit(1)
        )
        if for_update:
            statement = statement.with_for_update(of=Conversation).execution_options(
                populate_existing=True
            )
        return await session.scalar(statement)

    @classmethod
    async def save_draft(
        cls,
        session: AsyncSession,
        *,
        editor: Account,
        agent_id: str | None,
        start_over: bool,
        owner_id: str,
        name: str,
        description: str,
        instructions: str,
        skills: list[str],
        services: list[str],
        harness: str,
        model: str,
        is_private: bool,
    ) -> Conversation:
        """Keep the form of the agent editor as a draft, and return the preview
        conversation that runs it. ``agent_id`` names the published agent that the form
        edits, or the draft of a new agent after its first save. ``start_over`` puts an
        empty conversation in the preview's place. The draft must be able to run before
        it answers a message. Only a start over takes a harness or a skill that cannot run,
        or a service that no agent can use."""
        published = None
        conversation = None
        if agent_id:
            # Deletion locks the agent first. This does too.
            agent = await session.scalar(
                select(cls)
                .where(cls.id == agent_id, cls.is_active)
                .with_for_update(read=True)
                .execution_options(populate_existing=True)
            )
            conversation = await cls.get_preview(session, editor, agent_id, for_update=True)
            # A person reaches the draft of a published agent through that agent, and
            # only their own draft of a new one.
            if (
                not agent
                or agent.published_id
                or (agent.kind == AgentKind.DRAFT and not conversation)
                or (agent.kind == AgentKind.PUBLISHED and not agent.is_visible_to(editor))
            ):
                raise ObjectNotFound("agent", {"id": agent_id})
            if agent.kind == AgentKind.PUBLISHED:
                published = agent
                if not editor.can_edit(published):
                    raise PermissionDenied("Only the agent's owner or an admin can preview it.")
        await cls.check_owner(
            session,
            editor=editor,
            owner_id=owner_id,
            current_owner_id=published.owner_id if published else editor.id,
        )
        draft = (
            conversation.agent
            if conversation
            else cls(kind=AgentKind.DRAFT, published_id=published.id if published else None)
        )
        draft.owner_id = owner_id
        draft.name = name
        draft.description = description
        draft.instructions = instructions
        draft.skills = skills
        draft.services = services
        draft.harness = harness
        draft.model = model
        draft.is_private = is_private
        if not draft.is_visible_to(editor):
            owner = await session.get(Account, owner_id)
            raise PermissionDenied(constants.PRIVATE_AGENT_MESSAGE.format(owner=owner.username))
        if not start_over:
            await cls.check_harness(session, harness, model)
            draft.skills = await cls.get_skills(session, skills)
            draft.services = await cls.get_services(session, editor, services)
        session.add(draft)
        await session.flush()
        if start_over and conversation:
            await conversation.delete()
            conversation = None
        if not conversation:
            conversation = Conversation(account_id=editor.id, kind=ConversationKind.PREVIEW)
            session.add(conversation)
            conversation.agent = draft
        await session.flush()
        return conversation

    @staticmethod
    async def check_owner(
        session: AsyncSession, *, editor: Account, owner_id: str, current_owner_id: str
    ) -> None:
        """Only an admin gives an agent another owner. The owner is an operator account."""
        if owner_id != current_owner_id and not editor.is_admin:
            raise PermissionDenied("Only an admin can change an agent's owner.")
        owner = await session.get(Account, owner_id)
        if not owner or owner.kind != AccountKind.OPERATOR:
            raise ValidationError("Choose an operator account as the owner.")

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

    async def set_number(
        self, session: AsyncSession, *, editor: Account, number_id: str | None
    ) -> None:
        if number_id != self.number_id and not editor.is_admin:
            raise PermissionDenied("Only an admin can change an agent's number.")
        if number_id:
            if self.is_private:
                raise ValidationError("Only an agent for Everyone can answer a number.")
            other = await Agent.get_or_none(session, number_id=number_id)
            if other and other.id != self.id:
                raise ValidationError(f"The number already belongs to {other.name!r}.")
        self.number_id = number_id

    async def set_picture(
        self, session: AsyncSession, *, editor: Account, picture: str | None
    ) -> None:
        if picture and picture != (self.picture and self.picture.id):
            record = await session.get(FileRecord, picture)
            # The picture gets a public address. It must be a file that the editor uploaded.
            if not record or record.deleted_at or record.uploaded_by != editor.id:
                raise ValidationError(f"File {picture!r} is not a file you uploaded.")
            if record.content_type not in constants.PICTURE_CONTENT_TYPES:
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
            select(Agent.id).where(Agent.id == self.id, Agent.is_active).with_for_update()
        ):
            raise ObjectNotFound("agent", {"id": self.id})
        conversations = list(
            await session.scalars(
                select(Conversation)
                .where(Conversation.agent_id == self.id, Conversation.is_active)
                .order_by(Conversation.id)
                .with_for_update(of=Conversation)
            )
        )
        self.deleted_at = self.utc_now()
        self.channel_id = None
        self.number_id = None
        for conversation in conversations:
            await conversation.delete()
        for schedule in await session.scalars(
            select(Schedule)
            .where(
                Schedule.conversation_id.in_([conversation.id for conversation in conversations]),
                Schedule.is_active,
            )
            .order_by(Schedule.created_at.desc(), Schedule.id.desc())
        ):
            await schedule.delete()
        for conversation in conversations:
            if conversation.kind != ConversationKind.PREVIEW:
                await conversation.cancel_runs(failure="The agent was deleted.")
        for draft in await session.scalars(
            select(Agent).where(Agent.published_id == self.id, Agent.is_active).order_by(Agent.id)
        ):
            await draft.delete()

    async def get_billing(self, session: AsyncSession) -> dict:
        await self.check_harness(session, self.harness, self.model)
        config = await self.get_config(session)
        label = await provider_label(session, self.model.partition("/")[0])
        account = None
        if config.charged_account_id:
            account = await session.get(Account, config.charged_account_id)
        return {"method": config.billing, "provider_label": label, "account": account}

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
                            Conversation.agent_id == self.id,
                            Conversation.is_active,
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
                    .where(
                        Conversation.agent_id == self.id,
                        Conversation.is_active,
                    )
                    .order_by(Conversation.created_at, Conversation.id)
                )
            ),
            "schedules": await Schedule.list_for_agent(session, self.id),
            "runs": counts,
        }

    @classmethod
    async def list_workflows(
        cls,
        session: AsyncSession,
        agents: Sequence["Agent"],
        *,
        workflows: Sequence["type[Workflow]"],
    ) -> dict[str, list["type[Workflow]"]]:
        """Each of ``workflows`` that works as one of ``agents``, by the id of the agent. A
        workflow whose file names an agent works as that agent. A workflow that reads its
        agent from a value works as each agent that it recorded."""
        ids_by_slug = {agent.slug: agent.id for agent in agents}
        workflows_by_agent = {agent.id: [] for agent in agents}
        readers = {}
        for workflow in workflows:
            # Only the workflow of a manifest file names an agent.
            manifest = workflow.manifest
            if manifest and manifest.agent_read:
                readers[workflow.kind] = workflow
            elif manifest and manifest.agent in ids_by_slug:
                workflows_by_agent[ids_by_slug[manifest.agent]].append(workflow)
        agent_id = event_expression(Run.id, constants.AGENT_EVENT)
        records = await session.execute(
            select(Run.kind, agent_id)
            .where(Run.kind.in_(readers), agent_id.in_(workflows_by_agent))
            .distinct()
            .order_by(Run.kind)
        )
        for kind, recorded_id in records:
            workflows_by_agent[recorded_id].append(readers[kind])
        return workflows_by_agent

    @staticmethod
    def _select_agent_workflow_runs(
        agents: Sequence["Agent"],
        workflows: Sequence["type[Workflow]"],
        since: datetime,
        *columns: ColumnElement,
    ) -> Select:
        """The id of the agent, then ``columns``, of each run since ``since`` of one of
        ``workflows`` that recorded one of ``agents`` as its agent."""
        agent_id = event_expression(Run.id, constants.AGENT_EVENT)
        return (
            select(agent_id.label("workflow_agent_id"), *columns)
            .select_from(Run)
            .outerjoin(Conversation, Conversation.id == Run.conversation_id)
            .where(
                Run.kind.in_([workflow.kind for workflow in workflows]),
                agent_id.in_([agent.id for agent in agents]),
                # A chat with an agent counts the runs that it starts for that agent.
                Conversation.agent_id.is_(None),
                Run.created_at >= since,
            )
        )

    @classmethod
    async def list_costs(
        cls,
        session: AsyncSession,
        agents: Sequence["Agent"],
        *,
        workflows: Sequence["type[Workflow]"],
        since: datetime,
    ) -> dict[str, float]:
        """The chat and run cost of each of ``agents`` since ``since``, by the id of the agent.
        A run counts when it is of one of ``workflows``. A run that recorded an agent as its
        agent costs that agent."""
        agent_ids = [agent.id for agent in agents]
        kinds = [workflow.kind for workflow in workflows]
        runs = (
            select(Conversation.agent_id, func.coalesce(func.sum(AgentCall.cost_usd), 0.0))
            .join(Run, Run.id == AgentCall.run_id)
            .join(Conversation, Conversation.id == Run.conversation_id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                Conversation.is_active,
                Run.kind.in_(kinds),
                Run.created_at >= since,
            )
            .group_by(Conversation.agent_id)
        )
        turns = (
            select(Conversation.agent_id, func.coalesce(func.sum(Message.cost_usd), 0.0))
            .join(Message, Message.conversation_id == Conversation.id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                Conversation.is_active,
                Message.created_at >= since,
            )
            .group_by(Conversation.agent_id)
        )
        agent_workflow_runs = (
            cls._select_agent_workflow_runs(
                agents, workflows, since, func.coalesce(func.sum(AgentCall.cost_usd), 0.0)
            )
            .join(AgentCall, AgentCall.run_id == Run.id)
            .group_by("workflow_agent_id")
        )
        costs = dict.fromkeys(agent_ids, 0.0)
        for statement in (runs, turns, agent_workflow_runs):
            for agent_id, cost in await session.execute(statement):
                costs[agent_id] += cost
        return costs

    @classmethod
    async def list_activity(
        cls,
        session: AsyncSession,
        agents: Sequence["Agent"],
        *,
        workflows: Sequence["type[Workflow]"],
        since: datetime,
    ) -> dict[str, dict]:
        """Counts and the last ask of each of ``agents`` since ``since``, by the id of the
        agent, without conversation content. A person asks with a non-internal user message,
        a run of one of ``workflows`` from the chat, or a run of one of ``workflows`` that
        recorded the agent as its agent. ``runs`` counts each."""
        agent_ids = [agent.id for agent in agents]
        runs = (
            select(Conversation.agent_id, Run.account_id, Run.created_at)
            .join(Conversation, Conversation.id == Run.conversation_id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                Conversation.is_active,
                Run.kind.in_([workflow.kind for workflow in workflows]),
                Run.created_at >= since,
            )
        )
        messages = (
            select(Conversation.agent_id, Conversation.account_id, Message.created_at)
            .join(Message, Message.conversation_id == Conversation.id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                Conversation.is_active,
                Message.role == MessageRole.USER,
                Message.is_internal.is_(False),
                Message.created_at >= since,
            )
        )
        agent_workflow_runs = cls._select_agent_workflow_runs(
            agents, workflows, since, Run.account_id, Run.created_at
        )
        asks = union_all(messages, runs, agent_workflow_runs).subquery()
        costs = await cls.list_costs(session, agents, workflows=workflows, since=since)
        activity = {
            agent_id: {"runs": 0, "people": 0, "last_ask_at": None, "cost_usd": costs[agent_id]}
            for agent_id in agent_ids
        }
        for row in await session.execute(
            select(
                asks.c.agent_id,
                func.count().label("runs"),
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

    async def get_config(self, session: AsyncSession) -> AgentConfig:
        """A private agent runs on its owner's subscription, or on the install's API key when
        its harness takes no subscription. A public agent runs on the install's API key or,
        without one, on the unattended account's subscription."""
        harness = get_harness(self.harness)
        if self.is_private and "subscription" in harness.billing_options:
            return await self._build_config(
                session, account_id=self.owner_id, billing="subscription"
            )
        if self.is_private:
            return await self._build_config(session, account_id=self.owner_id, billing="api_key")
        try:
            return await self._build_config(session, account_id=None, billing="api_key")
        except HarnessNotConnectedError as error:
            no_key = error
        try:
            return await self._build_config(session, account_id=None, billing="subscription")
        except AgentConfigError:
            # The API key attempt already checked that the harness runs the model. A config
            # error here says only that the harness takes no subscription.
            raise no_key from None
        except HarnessNotConnectedError as error:
            label = await provider_label(session, self.model.partition("/")[0])
            raise HarnessNotConnectedError(
                f"add the {label} API key, or connect the unattended account's {label} "
                "subscription, in Settings → Providers."
            ) from error

    async def list_lessons(
        self, session: AsyncSession, *, states: Sequence[LessonState] = (LessonState.ACCEPTED,)
    ) -> list["Lesson"]:
        """The agent's lessons in ``states``, oldest first. The accepted ones are those that
        the agent reads after its instructions. A draft reads the lessons of the agent that
        it edits."""
        return list(
            await session.scalars(
                select(Lesson)
                .where(
                    Lesson.agent_id == (self.published_id or self.id),
                    Lesson.state.in_(states),
                )
                .order_by(Lesson.created_at, Lesson.id)
            )
        )

    async def list_unnoticed_proposals(self, session: AsyncSession) -> list["Lesson"]:
        """The proposals from other people's corrections that wait for the owner, and that no
        conversation of the owner with the agent showed yet, oldest first."""
        return list(
            await session.scalars(
                select(Lesson)
                .where(
                    Lesson.agent_id == self.id,
                    Lesson.state == LessonState.PROPOSED,
                    Lesson.corrected_by != self.owner_id,
                    ~select(Message.id)
                    .join(Conversation, Conversation.id == Message.conversation_id)
                    .where(Message.lesson_id == Lesson.id, Conversation.account_id == self.owner_id)
                    .exists(),
                )
                .order_by(Lesson.created_at, Lesson.id)
            )
        )

    async def list_enabled_skills(self, session: AsyncSession) -> list[str]:
        """The picked skills that are still enabled in Settings → Skills."""
        enabled_names = {skill.name for skill in await Skill.list_enabled(session)}
        return [name for name in self.skills if name in enabled_names]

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
            # A public agent runs on a subscription that is not the asker's. It loads no apps.
            include_apps=settings.include_apps and self.is_private,
        )

    @staticmethod
    async def check_harness(session: AsyncSession, harness: str, model: str) -> None:
        """The harness must run the model, and Chat must run on it."""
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

    @staticmethod
    async def get_skills(session: AsyncSession, names: list[str]) -> list[str]:
        """The names, each one time. Each skill must be enabled in Settings → Skills."""
        enabled_names = {skill.name for skill in await Skill.list_enabled(session)}
        for name in names:
            if name not in enabled_names:
                raise ValidationError(
                    f"Skill {name!r} is not enabled. Enable it in Settings → Skills."
                )
        return list(dict.fromkeys(names))

    @staticmethod
    async def get_services(session: AsyncSession, account: Account, names: list[str]) -> list[str]:
        """The names, each one time. An agent lists only what ``list_sign_ins`` names: a
        service with a sign-in, or an enabled MCP server."""
        known_names = {sign_in["name"] for sign_in in await list_sign_ins(session, account)}
        for name in names:
            if name not in known_names:
                raise ValidationError(
                    f"An agent cannot list {name!r}. It is not a service with a sign-in or "
                    "an enabled MCP server. Remove it from the agent's services."
                )
        return list(dict.fromkeys(names))


class Lesson(Model, Uuid7Pk):
    """A short rule that a person taught a saved agent: the rule and one clause of why. Every
    call of the agent reads its accepted lessons after its instructions."""

    __tablename__ = "agent_lessons"
    __table_args__ = (sqlalchemy.Index("agent_lessons_agent_idx", "agent_id", "state"),)

    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    text: Mapped[str]
    state: Mapped[str] = mapped_column(default=LessonState.PROPOSED)
    # The accepted lessons of the same agent that this one takes the place of: a patch of
    # one rule, or a merge of several. Accepting it retires them.
    replaces: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    # The conversation where the person made the correction. The lesson stays when the
    # conversation goes.
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="SET NULL")
    )
    corrected_by: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    # Who accepted or declined the proposal, or the person who withdrew it. When Druks
    # withdrew it because the owner had the rule already, it is the person too.
    decided_by: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), default=None
    )
    decided_at: Mapped[datetime | None] = mapped_column(default=None)
    # Who took the lesson out: retired it, rolled it back, moved it to the instructions, or
    # declined it after the lessons that it replaces changed. A moved lesson has its own
    # state; the others are retired. A lesson that a newer one replaced has none: the newer
    # lesson's ``decided_by`` records that.
    retired_by: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), default=None
    )
    retired_at: Mapped[datetime | None] = mapped_column(default=None)
    # The owner changed the text: of the proposal before accepting it, or of the accepted
    # lesson that this one replaces.
    is_edited: Mapped[bool] = mapped_column(default=False)
    # The first tool call of the conversation that read what people outside the
    # installation can write, such as a ticket or a web page: its MCP server, or None for a
    # web tool of the harness, its tool, its title and its input. It flags the lesson, and
    # the owner decides a flagged lesson on the agent's page only: what the call read can
    # carry instructions.
    outside_read: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), default=None)
    created_at: Mapped[datetime] = mapped_column(default=Model.utc_now)

    @property
    def is_flagged(self) -> bool:
        return bool(self.outside_read)

    @classmethod
    async def propose(
        cls,
        session: AsyncSession,
        *,
        agent_id: str,
        text: str,
        corrected_by: str,
        conversation_id: str | None = None,
        replaces: Sequence[str] = (),
        outside_read: dict | None = None,
    ) -> Self:
        """Propose a lesson to the agent's owner. A proposal from another person's
        correction stays unsent until that person sends it. A proposal from a conversation
        that read outside content (``outside_read``) is flagged, and only the owner
        decides it, on the agent's page. The text must differ from each
        lesson that the agent reads, that waits for the owner, or that the owner declined,
        and from each rule that the same person has not sent, or has kept back. A proposal
        replaces only accepted lessons, each one time, and with it the accepted lessons
        must stay within the cap. The text must hold nothing that the scan finds."""
        if threats := scan_for_threats(text):
            raise ValidationError(f"The text holds what the scan blocks: {', '.join(threats)}.")
        lessons = await cls._list_known(session, agent_id=agent_id, corrected_by=corrected_by)
        if repeated := cls._get_same_rule(lessons, text):
            raise ValidationError(
                f"A lesson with this rule is {repeated.state} already. Propose another rule."
            )
        accepted = {lesson.id: lesson for lesson in lessons if lesson.state == LessonState.ACCEPTED}
        if any(lesson_id not in accepted for lesson_id in replaces):
            raise ValidationError(
                "A proposal replaces only accepted lessons of its agent. Name them by id."
            )
        if len(set(replaces)) < len(replaces):
            raise ValidationError(
                "The proposal names a lesson that it replaces more than once. Name each "
                "lesson once."
            )
        state = LessonState.PROPOSED
        if corrected_by != await session.scalar(select(Agent.owner_id).where(Agent.id == agent_id)):
            state = LessonState.UNSENT
        lesson = cls(
            agent_id=agent_id,
            text=text,
            state=state,
            replaces=list(replaces),
            conversation_id=conversation_id,
            corrected_by=corrected_by,
            outside_read=outside_read,
        )
        cls.check_cap(
            [lesson, *(kept for kept_id, kept in accepted.items() if kept_id not in replaces)]
        )
        session.add(lesson)
        await session.flush()
        return lesson

    async def accept(
        self, session: AsyncSession, *, decided_by: Account, text: str | None = None
    ) -> None:
        """Make the agent read the lesson, and retire the lessons that it replaces. Each of
        them must still be accepted. The accepted lessons must stay within the cap. A
        ``text`` that differs from the proposed one replaces it, and marks the lesson
        edited."""
        replaced = await self._accept(session, decided_by=decided_by, text=text)
        logger.info(
            "Lesson %s of agent %s is accepted. Edited: %s. It replaces %d lessons of %d "
            "characters with %d.",
            self.id,
            self.agent_id,
            self.is_edited,
            len(replaced),
            sum(len(lesson.text) for lesson in replaced),
            len(self.text),
        )

    async def _accept(
        self, session: AsyncSession, *, decided_by: Account, text: str | None = None
    ) -> list["Lesson"]:
        """Accept the lesson, as ``accept`` describes. Returns the lessons that it retired."""
        accepted = await self._lock_accepted(session)
        self._check_proposed()
        if text and text != self.text:
            self.text = text
            self.is_edited = True
        if threats := scan_for_threats(self.text):
            raise ValidationError(
                f"The text holds what the scan blocks: {', '.join(threats)}. Every call of the "
                "agent reads the lesson. Rewrite it without them."
            )
        if any(lesson_id not in accepted for lesson_id in self.replaces):
            raise ValidationError(
                "The lessons that this proposal replaces changed after it was proposed. Decline "
                "it, and a later review can propose its rule again."
            )
        replaced = [accepted.pop(lesson_id) for lesson_id in self.replaces]
        self.check_cap([*accepted.values(), self])
        for lesson in replaced:
            lesson.state = LessonState.RETIRED
        self.state = LessonState.ACCEPTED
        self.decided_by = decided_by.id
        self.decided_at = self.utc_now()
        await session.flush()
        return replaced

    async def decline(self, session: AsyncSession, *, decided_by: Account) -> None:
        """Keep the proposal out of the agent's lessons, and record who declined it. A
        proposal whose replaced lessons changed is out of date, not rejected, so it ends
        retired, and a later review can propose its rule again."""
        accepted = await self._lock_accepted(session)
        self._check_proposed()
        self.decided_by = decided_by.id
        self.decided_at = self.utc_now()
        if all(lesson_id in accepted for lesson_id in self.replaces):
            self.state = LessonState.DECLINED
        else:
            self._retire(decided_by)
        await session.flush()
        logger.info("Lesson %s of agent %s is %s.", self.id, self.agent_id, self.state)

    async def send(self, session: AsyncSession) -> None:
        """Send the unsent proposal to the agent's owner, who decides it on the agent's
        page. Only the rule goes to the owner, not the conversation. When the owner has the
        same rule already, which can come after the proposal, Druks withdraws the proposal
        instead. The lesson's state then says which one happened."""
        await self._lock_accepted(session)
        self._check_unsent()
        lessons = await self._list_known(
            session, agent_id=self.agent_id, corrected_by=self.corrected_by
        )
        if self._get_same_rule([lesson for lesson in lessons if lesson.id != self.id], self.text):
            await self.withdraw(session, is_known=True)
        else:
            self.state = LessonState.PROPOSED
            await session.flush()
            logger.info("Lesson %s of agent %s is sent to the owner.", self.id, self.agent_id)

    async def withdraw(self, session: AsyncSession, *, is_known: bool = False) -> None:
        """Keep the unsent proposal back from the owner, as the person who made the
        correction decided, or because the owner has the same rule already (``is_known``)."""
        self._check_unsent()
        self.state = LessonState.WITHDRAWN
        self.decided_by = self.corrected_by
        self.decided_at = self.utc_now()
        await session.flush()
        withdrawn_by = "Druks: the owner has the rule" if is_known else "the person"
        logger.info(
            "Lesson %s of agent %s is withdrawn by %s.", self.id, self.agent_id, withdrawn_by
        )

    @staticmethod
    async def _list_known(
        session: AsyncSession, *, agent_id: str, corrected_by: str
    ) -> list["Lesson"]:
        """The lessons of the agent whose rule a proposal of ``corrected_by`` must not
        repeat: each one that the owner has, and each one that the same person has not sent
        or has kept back."""
        return list(
            await session.scalars(
                select(Lesson).where(
                    Lesson.agent_id == agent_id,
                    or_(
                        Lesson.state.in_(
                            (
                                LessonState.PROPOSED,
                                LessonState.ACCEPTED,
                                LessonState.DECLINED,
                                LessonState.MOVED,
                            )
                        ),
                        # A rule that a person has not sent to the owner stays theirs. It does
                        # not stop the same rule from another person.
                        and_(
                            Lesson.state.in_((LessonState.UNSENT, LessonState.WITHDRAWN)),
                            Lesson.corrected_by == corrected_by,
                        ),
                    ),
                )
            )
        )

    @staticmethod
    def _get_same_rule(lessons: Sequence["Lesson"], text: str) -> "Lesson | None":
        # A change of case or spacing does not make a rule new.
        return next(
            (
                lesson
                for lesson in lessons
                if lesson.text.casefold().split() == text.casefold().split()
            ),
            None,
        )

    def _check_unsent(self) -> None:
        if self.state != LessonState.UNSENT:
            raise ValidationError(
                f"The lesson is {self.state} already. Only the person who made the correction "
                "sends an unsent lesson to the owner, or keeps it back."
            )

    async def edit(self, session: AsyncSession, text: str, *, decided_by: Account) -> None:
        """Replace this accepted lesson with an accepted copy that holds ``text``. The copy
        keeps the source of this lesson. A rollback of the copy restores this lesson."""
        await self._lock_accepted(session)
        if self.state != LessonState.ACCEPTED:
            raise ValidationError(
                f"The lesson is {self.state}. Edit an accepted lesson, or accept a proposal "
                "with your text."
            )
        if text == self.text:
            raise ValidationError("The text is the lesson's text already. Change the text first.")
        lesson = Lesson(
            agent_id=self.agent_id,
            text=text,
            replaces=[self.id],
            conversation_id=self.conversation_id,
            corrected_by=self.corrected_by,
            is_edited=True,
            outside_read=self.outside_read,
        )
        session.add(lesson)
        await session.flush()
        await lesson._accept(session, decided_by=decided_by)
        logger.info(
            "Lesson %s of agent %s is edited into lesson %s.", self.id, self.agent_id, lesson.id
        )

    async def retire(self, session: AsyncSession, *, retired_by: Account) -> None:
        """Take the accepted lesson out of the agent's lessons, and record who did it."""
        await self._lock_accepted(session)
        if self.state != LessonState.ACCEPTED:
            raise ValidationError(f"The lesson is {self.state}. Only an accepted lesson retires.")
        self._retire(retired_by)
        await session.flush()
        logger.info(
            "Lesson %s of agent %s is retired by %s.", self.id, self.agent_id, retired_by.id
        )

    async def roll_back(self, session: AsyncSession, *, retired_by: Account) -> None:
        """Undo the acceptance of this lesson: retire it, and restore the lessons that it
        replaced. A chain of replacements unwinds one step at a time from its newest
        lesson. ``decided_by`` and ``decided_at`` keep the acceptance, and ``retired_by``
        records the rollback."""
        accepted = await self._lock_accepted(session)
        if self.state != LessonState.ACCEPTED:
            raise ValidationError(
                f"The lesson is {self.state}. Only an accepted lesson that replaced others "
                "rolls back."
            )
        if not self.replaces:
            raise ValidationError("The lesson replaced no lesson. Retire it instead.")
        replaced = list(
            await session.scalars(
                select(Lesson)
                .where(Lesson.id.in_(self.replaces))
                .execution_options(populate_existing=True)
            )
        )
        del accepted[self.id]
        self.check_cap([*accepted.values(), *replaced])
        for lesson in replaced:
            lesson.state = LessonState.ACCEPTED
        self._retire(retired_by)
        await session.flush()
        logger.info(
            "Lesson %s of agent %s is rolled back. It restores %d lessons.",
            self.id,
            self.agent_id,
            len(replaced),
        )

    async def move(self, session: AsyncSession, *, moved_by: Account) -> None:
        """Add the accepted lesson's text to the end of the agent's instructions, and take
        the lesson out of the agent's lessons, in one transaction. The lesson keeps its
        source and ``decided_by``."""
        await self._lock_accepted(session)
        if self.state != LessonState.ACCEPTED:
            raise ValidationError(
                f"The lesson is {self.state}. Only an accepted lesson moves to the instructions."
            )
        agent = await session.get(Agent, self.agent_id)
        agent.instructions = "\n\n".join(filter(None, (agent.instructions.rstrip(), self.text)))
        self.state = LessonState.MOVED
        self.retired_by = moved_by.id
        self.retired_at = self.utc_now()
        await session.flush()
        logger.info(
            "Lesson %s of agent %s is moved to the instructions by %s.",
            self.id,
            self.agent_id,
            moved_by.id,
        )

    def _check_proposed(self) -> None:
        if self.state != LessonState.PROPOSED:
            raise ValidationError(
                f"The lesson is {self.state} already. Only a proposal is accepted or declined."
            )

    def _retire(self, retired_by: Account) -> None:
        self.state = LessonState.RETIRED
        self.retired_by = retired_by.id
        self.retired_at = self.utc_now()

    @staticmethod
    def check_cap(lessons: Sequence["Lesson"]) -> None:
        """The lessons that an agent would read must stay within the cap."""
        size = sum(len(lesson.text) for lesson in lessons)
        if size > constants.LESSONS_CAP:
            raise ValidationError(
                f"The agent's accepted lessons would hold {size} characters, over the cap of "
                f"{constants.LESSONS_CAP}. Replace or retire a lesson first."
            )

    async def _lock_accepted(self, session: AsyncSession) -> dict[str, "Lesson"]:
        """The agent's accepted lessons by id, read again with this lesson. The agent's row
        stays locked until the transaction ends, so two decisions cannot both pass the cap."""
        if not await session.scalar(
            select(Agent.id).where(Agent.id == self.agent_id, Agent.is_active).with_for_update()
        ):
            raise ObjectNotFound("agent", {"id": self.agent_id})
        await session.refresh(self)
        return {
            lesson.id: lesson
            for lesson in await session.scalars(
                select(Lesson)
                .where(Lesson.agent_id == self.agent_id, Lesson.state == LessonState.ACCEPTED)
                .execution_options(populate_existing=True)
            )
        }


sqlalchemy.Index(
    "agents_name_lower_key",
    sqlalchemy.func.lower(Agent.name),
    unique=True,
    postgresql_where=text("deleted_at IS NULL AND kind = 'published'"),
)
sqlalchemy.Index(
    "agents_slug_key",
    Agent.slug,
    unique=True,
    postgresql_where=text("deleted_at IS NULL AND kind = 'published'"),
)
