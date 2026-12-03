import json
from collections.abc import Sequence
from datetime import datetime
from typing import Self

import sqlalchemy
from pydantic import ValidationError as OutputValidationError
from sqlalchemy import ForeignKey, func, literal, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents.constants import DRAFT_PROMPT, PICTURE_CONTENT_TYPES, PRIVATE_AGENT_MESSAGE
from druks.agents.enums import AgentKind
from druks.agents.schemas import AgentDraft
from druks.chat import service as chat_service
from druks.chat.enums import ConversationKind, MessageRole
from druks.chat.exceptions import ChatError
from druks.chat.models import Conversation, Message
from druks.core.models import SoftDelete, Uuid7Pk
from druks.durable.enums import ACTIVE_STATES, RunState
from druks.durable.models import AgentCall, Run
from druks.exceptions import ObjectNotFound, PermissionDenied, ValidationError
from druks.files import File, FileField
from druks.files.models import FileRecord
from druks.harnesses.config import AgentConfig, build_config, check_config
from druks.harnesses.exceptions import AgentConfigError, HarnessError, HarnessNotConnectedError
from druks.harnesses.models import ProviderCatalog
from druks.harnesses.providers import provider_label
from druks.harnesses.registry import get_harnesses
from druks.models import Model
from druks.schedules.models import Schedule
from druks.settings import get_settings
from druks.skills.models import Skill
from druks.user_settings.models import InstallationSettings


class Agent(Model, Uuid7Pk, SoftDelete):
    """An agent a person saves with its own instructions, skills, harness and model.
    Its owner can use it. Everyone can use it when it is public. A draft is the form of
    the agent editor, kept so that Try it can run it before a save."""

    __tablename__ = "agents"

    kind: Mapped[str] = mapped_column(
        default=AgentKind.PUBLISHED, server_default=text("'published'")
    )
    # The published agent that a draft edits. The draft of a new agent has none.
    published_id: Mapped[str | None] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), default=None
    )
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
                    cls.is_active,
                    cls.kind == AgentKind.PUBLISHED,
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
                cls.is_active,
                cls.kind == AgentKind.PUBLISHED,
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
                cls.is_active,
                cls.kind == AgentKind.PUBLISHED,
                sqlalchemy.func.lower(cls.name) == sqlalchemy.func.lower(name),
            )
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
        # Both sides lower in Postgres: Python lowers "İ" to two characters, Postgres
        # to one, so a mix would never match.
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
        harness: str,
        model: str,
        is_private: bool,
        channel_id: str | None = None,
        picture: str | None = None,
    ) -> "Agent":
        if await cls.get_for_name(session, name):
            raise ValidationError(f"An agent named {name!r} already exists.")
        await cls.check_harness(session, harness, model, is_private)
        agent = cls(
            name=name,
            description=description,
            instructions=instructions,
            skills=await cls.get_skills(session, skills),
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
            select(Agent.id).where(Agent.id == self.id, Agent.is_active).with_for_update()
        ):
            raise ObjectNotFound("agent", {"id": self.id})
        await self.check_owner(
            session, editor=editor, owner_id=owner_id, current_owner_id=self.owner_id
        )
        becomes_private = not self.is_private and is_private
        if becomes_private:
            channel_id = None
        else:
            self.is_private = is_private
            await self.set_channel(session, editor=editor, channel_id=channel_id)
        other = await Agent.get_for_name(session, name)
        if other and other.id != self.id:
            raise ValidationError(f"An agent named {name!r} already exists.")
        await self.check_harness(session, harness, model, is_private)
        await self.set_picture(session, editor=editor, picture=picture)
        self.owner_id = owner_id
        self.name = name
        self.description = description
        self.instructions = instructions
        self.skills = await self.get_skills(session, skills)
        self.harness = harness
        self.model = model
        self.is_private = is_private
        self.channel_id = channel_id
        if becomes_private:
            for schedule in await Schedule.list_for_agent(session, self.id):
                if schedule.account_id != owner_id:
                    await schedule.delete()
        await session.flush()

    @classmethod
    async def from_prompt(
        cls,
        session: AsyncSession,
        account: Account,
        prompt: str,
        *,
        harness: str,
        model: str,
        is_private: bool,
    ) -> "Agent":
        """A draft that the account's Chat model writes from the prompt. Druks does not
        save it. The draft names only enabled skills, and a harness, model and access
        that can run. A choice that cannot run becomes the given one, or else the first
        that can."""
        choices = []
        for catalog in await ProviderCatalog.list_all(session):
            if not catalog.models:
                continue
            for installed_harness in get_harnesses():
                for private_access in (True, False):
                    candidate = cls(
                        harness=installed_harness.name,
                        model=catalog.models[0]["id"],
                        is_private=private_access,
                        owner_id=account.id,
                    )
                    try:
                        await cls.check_harness(
                            session, candidate.harness, candidate.model, private_access
                        )
                        await candidate.get_config(session)
                    except (HarnessError, ValidationError):
                        continue
                    choices.extend(
                        {
                            "harness": installed_harness.name,
                            "model": catalog_model["id"],
                            "isPrivate": private_access,
                        }
                        for catalog_model in catalog.models
                    )
        if not choices:
            raise ValidationError(
                "No model can run this agent. Connect a subscription or add a shared API key "
                "in Settings → Providers."
            )
        skills = [
            {"name": skill.name, "description": skill.description}
            for skill in await Skill.list_enabled(session)
        ]
        try:
            reply = await chat_service.get_reply(
                session,
                account.id,
                DRAFT_PROMPT.format(
                    skills=json.dumps(skills),
                    choices=json.dumps(choices),
                    prompt=json.dumps(prompt),
                ),
            )
        except ChatError as error:
            raise ValidationError(f"Could not draft the agent: {error}") from error
        # A model can write prose around the object, so each brace is a candidate start.
        decoder = json.JSONDecoder()
        draft_fields = {field.alias or name for name, field in AgentDraft.model_fields.items()}
        for start in (index for index, character in enumerate(reply) if character == "{"):
            try:
                values, _ = decoder.raw_decode(reply, start)
            except json.JSONDecodeError:
                continue
            if draft_fields <= values.keys():
                break
        else:
            raise ValidationError("The model returned an invalid draft. Try again.")
        try:
            draft = AgentDraft.model_validate(values)
        except OutputValidationError as error:
            raise ValidationError("The model returned an invalid draft. Try again.") from error
        choice = {"harness": draft.harness, "model": draft.model, "isPrivate": draft.is_private}
        if choice not in choices:
            given = {"harness": harness, "model": model, "isPrivate": is_private}
            choice = given if given in choices else choices[0]
        await cls.check_harness(session, choice["harness"], choice["model"], choice["isPrivate"])
        enabled = {skill["name"] for skill in skills}
        return cls(
            kind=AgentKind.DRAFT,
            owner_id=account.id,
            name=draft.name,
            description=draft.description,
            instructions=draft.instructions,
            skills=await cls.get_skills(
                session, [name for name in draft.skills if name in enabled]
            ),
            harness=choice["harness"],
            model=choice["model"],
            is_private=choice["isPrivate"],
        )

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
        harness: str,
        model: str,
        is_private: bool,
    ) -> Conversation:
        """Keep the form of the agent editor as a draft, and return the preview
        conversation that runs it. ``agent_id`` names the published agent that the form
        edits, or the draft of a new agent after its first save. ``start_over`` puts an
        empty conversation in the preview's place. The draft must be able to run before
        it answers a message, so only a start over takes a harness or a skill that
        cannot run."""
        published = None
        conversation = None
        if agent_id:
            # Deletion locks the agent first, so this does too.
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
            ):
                raise ObjectNotFound("agent", {"id": agent_id})
            if agent.kind == AgentKind.PUBLISHED:
                published = agent
                if not editor.can_edit(published):
                    raise PermissionDenied("Only the agent's owner or an admin can preview it.")
                if not editor.can_talk_to(published):
                    raise PermissionDenied(PRIVATE_AGENT_MESSAGE)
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
        draft.harness = harness
        draft.model = model
        draft.is_private = is_private
        if not editor.can_talk_to(draft):
            raise PermissionDenied(PRIVATE_AGENT_MESSAGE)
        if not start_over:
            await cls.check_harness(session, harness, model, is_private)
            draft.skills = await cls.get_skills(session, skills)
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
        await self.check_harness(session, self.harness, self.model, self.is_private)
        config = await self.get_config(session)
        return {
            "method": config.billing,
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
    async def list_costs(
        cls,
        session: AsyncSession,
        agent_ids: Sequence[str],
        *,
        kinds: Sequence[str],
        since: datetime,
    ) -> dict[str, float]:
        """Each agent's chat and run cost since ``since``. Runs must match ``kinds``."""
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
        costs = dict.fromkeys(agent_ids, 0.0)
        for statement in (runs, turns):
            for agent_id, cost in await session.execute(statement):
                costs[agent_id] += cost
        return costs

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
                Conversation.is_active,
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
                Conversation.is_active,
                Message.role == MessageRole.USER,
                Message.is_internal.is_(False),
                Message.created_at >= since,
            )
        )
        asks = messages.union_all(runs).subquery()
        costs = await cls.list_costs(session, agent_ids, kinds=kinds, since=since)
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
    async def check_harness(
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
    async def get_skills(session: AsyncSession, names: list[str]) -> list[str]:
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
    postgresql_where=text("deleted_at IS NULL AND kind = 'published'"),
)
