from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import sqlalchemy
from croniter import croniter
from sqlalchemy import ForeignKey, Index, func, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from druks import ui
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.core.models import Uuid7Pk, uuid7_str
from druks.durable.constants import TASK_QUEUE
from druks.durable.dbos_state import workflow_status
from druks.durable.enums import ACTIVE_STATES, WorkflowEvent
from druks.events.models import Event
from druks.exceptions import ObjectNotFound, PermissionDenied
from druks.files import FileField
from druks.files.datastructures import File
from druks.files.models import FileRecord
from druks.models import Base, Model
from druks.notifications.models import Notification
from druks.registry import channel_registry, get_app
from druks.secrets.models import VaultSecret
from druks.user_settings.models import InstallationSettings, SettingsOverride

from .constants import (
    CANCEL_TURNS_WORKFLOW,
    MODEL_CARD_PAGE,
    ONBOARDING_STEPS,
    ONBOARDING_TITLE,
    SHOWN_PAGE_ADDRESS,
    WELCOME_MESSAGE,
)
from .enums import ConversationSource, MessageRole, MessageState
from .exceptions import ReminderError

if TYPE_CHECKING:
    from druks.agents.models import Agent

    from .channels.base import Channel


class Message(Base, Uuid7Pk):
    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("chat_messages_conversation_idx", "conversation_id", "created_at"),
        Index("chat_messages_file_idx", "file", postgresql_where=text("file IS NOT NULL")),
    )

    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(default=MessageRole.USER)
    body: Mapped[str]
    # The message a reply answers.
    reply_to: Mapped[str | None] = mapped_column(ForeignKey("chat_messages.id", ondelete="CASCADE"))
    state: Mapped[str | None]
    tool_calls: Mapped[list[dict]] = mapped_column(JSONB, default=list)
    # The question that a web reply asks: its prompt, and its choices or its fields.
    question: Mapped[dict | None] = mapped_column(JSONB, default=None)
    # The druks.ui blocks that a reply shows after its text, as JSON.
    blocks: Mapped[list[dict] | None] = mapped_column(JSONB, default=None)
    # The address of the app page that the message shows after its text, such as
    # "/field_notes/notes/7". The web chat reads the page each time it draws the message.
    shown_page: Mapped[str | None]
    # Druks wrote it for the agent. It never reaches the source.
    is_internal: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    # The message's id at its source. Druks records a reply's id before it sends the
    # reply. Then Druks can tell that the source's copy of the reply is its own.
    source_id: Mapped[str | None] = mapped_column(unique=True)
    file: Mapped[File | None] = FileField()
    # What the person said in the message's voice note.
    transcript: Mapped[str] = mapped_column(default="", server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    delivered_at: Mapped[datetime | None]

    @property
    def answer(self) -> str:
        """The text after the agent's last tool call. The text before it is the agent's
        notes."""
        start = max((call["textOffset"] for call in self.tool_calls), default=0)
        return self.body[start:]

    @property
    def answer_blocks(self) -> list[dict]:
        """The answer as druks.ui blocks, as JSON: its text, then the blocks that the reply
        shows."""
        text = ui.Markdown(self.answer).model_dump(mode="json", by_alias=True)
        return [text, *(self.blocks or [])]

    @classmethod
    async def get_for_source_id(cls, session: AsyncSession, source_id: str) -> "Message | None":
        return await session.scalar(select(cls).where(cls.source_id == source_id))

    async def mark_delivered(self, session: AsyncSession) -> bool:
        """Mark the message delivered, unless a Stop cancelled it first."""
        result = await session.execute(
            update(Message)
            .where(
                Message.id == self.id,
                Message.state.in_((MessageState.PENDING, MessageState.DEFERRED)),
                Message.conversation_id.in_(
                    select(Conversation.id).where(Conversation.deleted_at.is_(None))
                ),
            )
            .values(state=MessageState.DELIVERED, delivered_at=Base.utc_now())
            .returning(Message.id)
        )
        return bool(result.scalar_one_or_none())

    async def cancel_pending(self, session: AsyncSession) -> bool:
        """Cancel the message, unless delivery marked it delivered first."""
        result = await session.execute(
            update(Message)
            .where(Message.id == self.id, Message.state == MessageState.PENDING)
            .values(state=MessageState.CANCELLED)
            .returning(Message.id)
        )
        return bool(result.scalar_one_or_none())


class Turn(Base):
    """A chat turn, keyed by its message. The creation time is when the turn ended."""

    __tablename__ = "chat_turns"
    __table_args__ = (
        Index("chat_turns_conversation_idx", "conversation_id", "created_at"),
        Index("chat_turns_agent_idx", "agent_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        ForeignKey("chat_messages.id", ondelete="CASCADE"), primary_key=True
    )
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="CASCADE")
    )
    agent_id: Mapped[str | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    model: Mapped[str]
    cost_usd: Mapped[float]
    created_at: Mapped[datetime]

    @staticmethod
    def get_cost(status: dict, cost_usd: float | None) -> float:
        # Harness providers import the chat models through notifications.
        from druks.harnesses.registry import get_harness  # noqa: PLC0415

        if cost_usd is not None:  # ast-grep-ignore: rule-2 -- Zero is a reported cost.
            return cost_usd
        if status["usage"]:
            return get_harness(status["harness"]).get_token_cost(
                status["usage"], before=status["usageBefore"]
            )
        return 0.0

    @classmethod
    def record(
        cls,
        session: AsyncSession,
        *,
        conversation: "Conversation",
        message: Message,
        status: dict,
        cost_usd: float | None,
    ) -> None:
        session.add(
            cls(
                id=message.id,
                conversation_id=conversation.id,
                agent_id=conversation.agent_id,
                account_id=conversation.account_id,
                model=status["model"],
                cost_usd=cls.get_cost(status, cost_usd),
                created_at=cls.utc_now(),
            )
        )


class Conversation(Base, Uuid7Pk):
    __tablename__ = "chat_conversations"
    __table_args__ = (
        Index("chat_conversations_account_idx", "account_id", "created_at"),
        Index(
            "chat_conversations_session_file_idx",
            "session_file",
            postgresql_where=text("session_file IS NOT NULL"),
        ),
        Index(
            "chat_conversations_user_idx",
            "connection_id",
            "account_id",
            "user_id",
            "thread_id",
            "agent_id",
            unique=True,
            postgresql_where=text("connection_id IS NOT NULL AND deleted_at IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "chat_conversations_agent_idx",
            "agent_id",
            postgresql_where=text("agent_id IS NOT NULL"),
        ),
        Index(
            "chat_conversations_onboarding_idx",
            "account_id",
            unique=True,
            postgresql_where=text("is_onboarding AND deleted_at IS NULL"),
        ),
        Index(
            "chat_conversations_draft_idx",
            "account_id",
            "draft_key",
            unique=True,
            postgresql_where=text("draft_key IS NOT NULL AND deleted_at IS NULL"),
        ),
    )

    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    account: Mapped[Account] = relationship(lazy="joined")
    source: Mapped[str] = mapped_column(default=ConversationSource.WEB)
    # The channel connection that the conversation arrives on.
    connection_id: Mapped[str | None] = mapped_column(ForeignKey("vault.id", ondelete="RESTRICT"))
    # SQLAlchemy loads it in its own query. A join would give the vault's encrypted
    # column a NULL.
    connection: Mapped[VaultSecret | None] = relationship(lazy="selectin")
    # The person who writes, as the source names them.
    user_id: Mapped[str | None]
    user_name: Mapped[str] = mapped_column(default="", server_default=text("''"))
    user_phone: Mapped[str] = mapped_column(default="", server_default=text("''"))
    # The conversation's thread on the connection, as its channel names it: a Slack
    # thread or a Telegram topic. Empty for a direct chat. Only the channel that wrote
    # the value reads what is inside it.
    thread_id: Mapped[str] = mapped_column(default="", server_default=text("''"))
    title: Mapped[str | None]
    is_pinned: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    # Off when the person asked that their untagged replies in the thread reach its agent.
    is_tag_required: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    # On when Druks made the conversation for reports, such as a schedule's at the top of
    # a room. Its person reads it and cannot write in it.
    is_internal: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    # On for Set up Druks, the conversation that Druks starts for a new operator. The flag
    # marks it, not its title: another conversation can have the same title.
    is_onboarding: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    session_file: Mapped[File | None] = FileField()
    # The saved agent that answers instead of the Bot.
    agent_id: Mapped[str | None] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    saved_agent: Mapped["Agent | None"] = relationship(
        lazy="joined",
        primaryjoin="and_(Conversation.agent_id == Agent.id, Agent.deleted_at.is_(None))",
    )
    draft_key: Mapped[str | None]
    draft: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    deleted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    messages: Mapped[list[Message]] = relationship(
        order_by=(Message.created_at, Message.id), viewonly=True
    )

    @property
    def is_test(self) -> bool:
        return bool(self.draft_key)

    @property
    def agent(self) -> "Agent | None":
        # Agent imports the conversation models.
        from druks.agents.models import Agent  # noqa: PLC0415

        if self.is_test:
            return Agent(**self.draft)
        return self.saved_agent

    @property
    def channel(self) -> "type[Channel] | None":
        """The channel that the conversation arrives through. A web conversation has none."""
        return channel_registry.get(self.source)

    @property
    def sandbox_scope(self) -> str:
        """The account's sandbox scope: a draft, a saved agent, or Chat."""
        if self.is_test:
            return f"draft:{self.draft_key}"
        return f"agent:{self.agent_id}" if self.agent_id else "chat"

    @property
    def admin_account_id(self) -> str | None:
        """The admin account of the app connection that the conversation arrives on."""
        if self.connection and "admin" in self.connection.identity:
            return self.connection.identity["admin"]["account_id"]
        return

    def is_answerable_by(self, account_id: str | None) -> bool:
        """Whether the account may answer a question that the conversation's run asks.
        On a connection with an admin, only its admin may."""
        if self.is_test:
            return account_id == self.account_id
        if admin_account_id := self.admin_account_id:
            return account_id == admin_account_id
        return True

    @classmethod
    async def get_or_none(
        cls, session: AsyncSession, conversation_id: str, *, for_share: bool = False
    ) -> "Conversation | None":
        statement = select(cls).where(
            cls.id == conversation_id,
            cls.deleted_at.is_(None),
            sqlalchemy.or_(cls.agent_id.is_(None), cls.saved_agent.has()),
        )
        if for_share:
            statement = statement.with_for_update(read=True, of=cls)
        # Delivery reuses its session across turns; access and deletion can change between them.
        return await session.scalar(statement.execution_options(populate_existing=True))

    @classmethod
    async def create(
        cls, session: AsyncSession, *, account_id: str, body: str, agent_id: str | None = None
    ) -> "Conversation":
        """A new conversation and its first message."""
        if agent_id:
            # Agent imports the conversation models.
            from druks.agents.models import Agent  # noqa: PLC0415

            if not await session.scalar(
                select(Agent.id)
                .where(Agent.id == agent_id, Agent.deleted_at.is_(None))
                .with_for_update(read=True)
            ):
                raise PermissionDenied(
                    "This agent was deleted. Start a new chat with another agent."
                )
        conversation = cls(account_id=account_id, agent_id=agent_id)
        session.add(conversation)
        await session.flush()
        await conversation.create_message(session, body)
        return conversation

    @classmethod
    async def create_onboarding(cls, session: AsyncSession, *, account_id: str) -> "Conversation":
        """Set up Druks for a new operator, pinned in Chat. Druks writes the welcome itself,
        with the model card, so no turn starts."""
        conversation = cls(
            account_id=account_id, title=ONBOARDING_TITLE, is_pinned=True, is_onboarding=True
        )
        session.add(conversation)
        await session.flush()
        await conversation.create_message(
            session, WELCOME_MESSAGE, role=MessageRole.ASSISTANT, shown_page=MODEL_CARD_PAGE
        )
        return conversation

    @classmethod
    async def get_onboarding(cls, session: AsyncSession, account_id: str) -> "Conversation | None":
        """The account's Set up Druks."""
        return await session.scalar(
            select(cls).where(
                cls.account_id == account_id, cls.is_onboarding, cls.deleted_at.is_(None)
            )
        )

    async def get_onboarding_steps_done(self, session: AsyncSession) -> int:
        """How many of the four steps of Set up Druks are done. A step is done when its
        fact holds or a later step is done."""
        # The durable models load the chat package, and so this module, before Run exists.
        # The harness config loads this module through the notification outbox.
        from druks.durable.models import Run  # noqa: PLC0415
        from druks.harnesses.config import has_credential  # noqa: PLC0415

        # Step 4: a run started from the conversation, in any state. Druks keeps no tools
        # card, so steps 2 and 3 are done only with it.
        if await session.scalar(select(Run.id).where(Run.conversation_id == self.id).limit(1)):
            return ONBOARDING_STEPS
        # Step 1: the Chat Bot, the agent of Set up Druks, has a credential for the person.
        settings = await InstallationSettings.get_or_create(session)
        bot = get_app("chat").bot
        model = await SettingsOverride.agent_model(session, bot.id, settings=settings)
        billing = await SettingsOverride.agent_billing(session, bot.id, settings=settings)
        if await has_credential(session, model.value, billing.value, account_id=self.account_id):
            return 1
        return 0

    @classmethod
    async def get_or_create_for_user(
        cls,
        session: AsyncSession,
        connection: VaultSecret,
        account_id: str,
        *,
        source: ConversationSource,
        user_id: str,
        user_name: str,
        user_phone: str,
        thread_id: str,
        agent_id: str | None = None,
    ) -> "Conversation":
        """The one conversation of a person with an agent or with the Bot, in a thread or
        a direct chat on a channel's connection. It belongs to the account that the person
        routes to. It keeps the name that the person shows now."""
        if agent_id:
            # Agent imports the conversation models.
            from druks.agents.models import Agent  # noqa: PLC0415

            if not await session.scalar(
                select(Agent.id)
                .where(Agent.id == agent_id, Agent.deleted_at.is_(None))
                .with_for_update(read=True)
            ):
                raise PermissionDenied(
                    "This agent was deleted. Start a new chat with another agent."
                )
        await session.execute(
            insert(cls)
            .values(
                id=uuid7_str(),
                account_id=account_id,
                source=source,
                connection_id=connection.id,
                user_id=user_id,
                user_name=user_name,
                user_phone=user_phone,
                thread_id=thread_id,
                agent_id=agent_id,
                created_at=Base.utc_now(),
            )
            .on_conflict_do_nothing(
                index_elements=["connection_id", "account_id", "user_id", "thread_id", "agent_id"],
                index_where=text("connection_id IS NOT NULL AND deleted_at IS NULL"),
            )
        )
        conversation = await session.scalar(
            select(cls).where(
                cls.deleted_at.is_(None),
                cls.connection_id == connection.id,
                cls.account_id == account_id,
                cls.user_id == user_id,
                cls.thread_id == thread_id,
                cls.agent_id.is_not_distinct_from(agent_id),
            )
        )
        if user_name:
            conversation.user_name = user_name
        return conversation

    @classmethod
    async def get_thread_owner(
        cls,
        session: AsyncSession,
        connection: VaultSecret,
        *,
        thread_id: str,
    ) -> "Agent | None":
        """The agent that owns a thread on a channel's connection: the agent of the
        conversation that a person last wrote in there, on the channel. A conversation
        with the Bot owns nothing."""
        from druks.agents.models import Agent  # noqa: PLC0415

        return await session.scalar(
            select(Agent)
            .join(cls, cls.agent_id == Agent.id)
            .join(Message, Message.conversation_id == cls.id)
            .where(
                cls.deleted_at.is_(None),
                cls.connection_id == connection.id,
                cls.thread_id == thread_id,
                Agent.deleted_at.is_(None),
                # Only what a person wrote on the channel has their role and a source
                # id. An agent's reply has another role. A click on a button, a run's
                # report and a message from the dashboard have no source id.
                Message.role == MessageRole.USER,
                Message.source_id.is_not(None),
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )

    @classmethod
    async def is_tag_required_for_user(
        cls,
        session: AsyncSession,
        connection: VaultSecret,
        *,
        user_id: str,
        thread_id: str,
    ) -> bool:
        """Whether a person must tag the bot in a thread on a channel's connection. The
        choice is theirs for the thread, so no tag is required once any of their
        conversations there holds it off."""
        has_optional_tag = await session.scalar(
            select(cls.id)
            .where(
                cls.deleted_at.is_(None),
                cls.connection_id == connection.id,
                cls.user_id == user_id,
                cls.thread_id == thread_id,
                ~cls.is_tag_required,
            )
            .limit(1)
        )
        return not has_optional_tag

    async def set_tag_required(self, session: AsyncSession, is_required: bool) -> None:
        """Require a tag from the conversation's person in its thread, or stop requiring
        one. Each of their conversations in the thread takes the choice, so that it
        stays when the thread moves to another agent."""
        await session.execute(
            update(Conversation)
            .where(
                Conversation.deleted_at.is_(None),
                Conversation.connection_id == self.connection_id,
                Conversation.user_id == self.user_id,
                Conversation.thread_id == self.thread_id,
            )
            .values(is_tag_required=is_required)
        )

    @classmethod
    async def get_for_thread(
        cls,
        session: AsyncSession,
        connection: VaultSecret,
        *,
        account_id: str,
        thread_id: str,
    ) -> "Conversation | None":
        """An account's conversation in a thread on a channel's connection."""
        return await session.scalar(
            select(cls)
            .where(
                cls.deleted_at.is_(None),
                cls.connection_id == connection.id,
                cls.account_id == account_id,
                cls.thread_id == thread_id,
            )
            .limit(1)
        )

    @classmethod
    def _for_account(cls, account: Account) -> sqlalchemy.ColumnElement[bool]:
        """The account's own conversations. A number's admin also has the direct chats
        of everyone who wrote to the number."""
        own = cls.account_id == account.id
        if account.kind == AccountKind.BOT_ADMIN:
            admin_numbers = select(cls.connection_id).where(own, cls.deleted_at.is_(None))
            direct_chats = sqlalchemy.and_(
                cls.connection_id.in_(admin_numbers), cls.thread_id == ""
            )
            return sqlalchemy.or_(own, direct_chats)
        return own

    async def create_message(
        self,
        session: AsyncSession,
        body: str,
        *,
        role: MessageRole = MessageRole.USER,
        reply_to: Message | None = None,
        tool_calls: list[dict] | None = None,
        question: dict | None = None,
        blocks: list[dict] | None = None,
        shown_page: str | None = None,
        is_internal: bool = False,
        source_id: str | None = None,
        file: File | None = None,
        transcript: str = "",
        state: MessageState = MessageState.PENDING,
    ) -> Message:
        """A message in the conversation. The person's message starts in ``state``:
        pending, or deferred when it waits for a turn that another message starts.
        ``shown_page`` is the address of an app page."""
        if not await Conversation.get_or_none(session, self.id, for_share=True):
            raise PermissionDenied("This agent was deleted. Start a new chat with another agent.")
        if shown_page and not SHOWN_PAGE_ADDRESS.fullmatch(shown_page):
            raise ValueError(
                f"A message cannot show {shown_page!r}. Give the address of an app page, such "
                "as '/field_notes/notes/7'. Each part holds only letters, digits, and the "
                "characters . _ ~ -, and does not start with a dot."
            )
        message = Message(
            conversation_id=self.id,
            role=role,
            body=body,
            reply_to=reply_to.id if reply_to else None,
            state=state if role == MessageRole.USER else None,
            tool_calls=tool_calls or [],
            question=question,
            blocks=blocks,
            shown_page=shown_page,
            is_internal=is_internal,
            source_id=source_id,
            file=file,
            transcript=transcript,
        )
        session.add(message)
        await session.flush()
        return message

    @classmethod
    async def get_for_account(
        cls, session: AsyncSession, conversation_id: str, account: Account
    ) -> "Conversation | None":
        conversation = await session.scalar(
            select(cls).where(cls.id == conversation_id, cls._for_account(account))
        )
        if conversation and conversation.is_test:
            conversation.check_test_access(account)
        return conversation

    def check_test_access(self, account: Account) -> None:
        if self.account_id != account.id:
            raise PermissionDenied("Only the person who made this test can open it.")
        if self.agent_id and (not self.saved_agent or not account.can_edit(self.saved_agent)):
            raise PermissionDenied("Only the agent's owner or an admin can test it.")
        if (self.saved_agent and not account.can_talk_to(self.saved_agent)) or (
            not account.can_talk_to(self.agent)
        ):
            raise PermissionDenied(PRIVATE_AGENT_MESSAGE)

    @classmethod
    async def get_test(
        cls, session: AsyncSession, account: Account, draft_key: str
    ) -> "Conversation | None":
        conversation = await session.scalar(
            select(cls).where(
                cls.account_id == account.id,
                cls.draft_key == draft_key,
                cls.deleted_at.is_(None),
            )
        )
        if conversation:
            conversation.check_test_access(account)
        return conversation

    async def delete(self) -> None:
        # The engine and outbox import Conversation.
        from druks.durable.engine import enqueue_in_transaction  # noqa: PLC0415
        from druks.notifications.outbox import close_questions  # noqa: PLC0415

        session = self.session
        if not await session.scalar(
            select(Conversation.id)
            .where(Conversation.id == self.id, Conversation.deleted_at.is_(None))
            .with_for_update()
        ):
            raise ObjectNotFound("conversation", {"id": self.id})
        self.deleted_at = Base.utc_now()
        await session.flush()
        await session.execute(
            update(Message)
            .where(
                Message.conversation_id == self.id,
                Message.state.in_((MessageState.PENDING, MessageState.DEFERRED)),
            )
            .values(state=MessageState.CANCELLED)
        )
        await close_questions(session, self.id)
        await enqueue_in_transaction(
            session,
            {
                "workflow_name": CANCEL_TURNS_WORKFLOW,
                "queue_name": TASK_QUEUE,
                "workflow_id": f"{CANCEL_TURNS_WORKFLOW}:{self.id}",
            },
            self.id,
        )
        if self.is_test:
            await self.cancel_runs(failure="The test conversation was deleted.")

    async def cancel_runs(self, *, failure: str) -> None:
        # The durable layer imports the chat models.
        from druks.durable.models import Run  # noqa: PLC0415

        for run in await self.session.scalars(
            select(Run).where(Run.conversation_id == self.id, Run.state.in_(ACTIVE_STATES))
        ):
            subject = await run.get_subject()
            # cancel() expires this computed column, so read it before the flush.
            key = run.subject_key
            await run.cancel(failure=failure)
            if subject:
                await Event.emit(
                    self.session,
                    type=WorkflowEvent.CANCELLED,
                    subject=subject,
                    key=key,
                    run=run.id,
                    kind=run.kind,
                    facts={"failure": failure},
                    app=run.workflow.app if run.workflow else None,
                )

    @classmethod
    async def list_for_account(
        cls, session: AsyncSession, account: Account
    ) -> list["Conversation"]:
        return list(
            await session.scalars(
                select(cls)
                .where(cls._for_account(account), cls.deleted_at.is_(None), cls.draft_key.is_(None))
                .order_by(cls.last_message_at.desc(), cls.id.desc())
            )
        )

    @classmethod
    async def list_for_connection(
        cls, session: AsyncSession, connection_id: str
    ) -> list["Conversation"]:
        return list(
            await session.scalars(
                select(cls)
                .where(cls.connection_id == connection_id, cls.deleted_at.is_(None))
                .order_by(cls.created_at.desc(), cls.id.desc())
            )
        )

    async def get_message(self, session: AsyncSession, message_id: str) -> Message | None:
        """One of the person's messages in this conversation."""
        return await session.scalar(
            select(Message).where(
                Message.id == message_id,
                Message.conversation_id == self.id,
                Message.role == MessageRole.USER,
            )
        )

    async def get_first_internal_message(self, session: AsyncSession) -> Message | None:
        """The first message that Druks wrote for the agent."""
        return await session.scalar(
            select(Message)
            .where(Message.conversation_id == self.id, Message.is_internal)
            .order_by(Message.created_at, Message.id)
            .limit(1)
        )

    async def get_unanswered_message(self, session: AsyncSession) -> Message | None:
        """The message whose turn comes first. That is the newest delivered message, which
        names the turn that the agent answers now. Else it is the oldest pending message."""
        delivered_message = await session.scalar(
            select(Message)
            .where(Message.conversation_id == self.id, Message.state == MessageState.DELIVERED)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )
        return delivered_message or await session.scalar(
            select(Message)
            .where(Message.conversation_id == self.id, Message.state == MessageState.PENDING)
            .order_by(Message.created_at, Message.id)
            .limit(1)
        )

    async def get_answered_source_id(self, session: AsyncSession, message: Message) -> str:
        """The source id of the person's message that a reply to ``message`` answers:
        ``message`` itself, else the person's newest message before it."""
        return await session.scalar(
            select(Message.source_id)
            .where(
                Message.conversation_id == self.id,
                Message.role == MessageRole.USER,
                Message.source_id.is_not(None),
                tuple_(Message.created_at, Message.id) <= (message.created_at, message.id),
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )

    async def list_reply_source_ids(self, session: AsyncSession) -> list[str]:
        """The ids at the source of the replies Druks sent in this conversation. A reply
        that asks a question goes out as the message of the question's notification."""
        replies = select(Message.source_id).where(
            Message.conversation_id == self.id,
            Message.role == MessageRole.ASSISTANT,
            Message.source_id.is_not(None),
        )
        questions = select(Notification.message_id).where(
            Notification.conversation_id == self.id,
            Notification.run_id.is_(None),
            Notification.message_id.is_not(None),
        )
        return list(await session.scalars(replies.union_all(questions)))

    async def list_pending_messages(self, session: AsyncSession) -> list[Message]:
        """The messages that wait for the next turn, oldest first: the pending messages,
        and the deferred messages that join them."""
        return list(
            await session.scalars(
                select(Message)
                .where(
                    Message.conversation_id == self.id,
                    Message.state.in_((MessageState.PENDING, MessageState.DEFERRED)),
                )
                .order_by(Message.created_at, Message.id)
            )
        )

    async def end_turn(self, session: AsyncSession, state: MessageState) -> list[Message]:
        """Give every message of the running turn its final state, and return those messages."""
        return list(
            await session.scalars(
                update(Message)
                .where(Message.conversation_id == self.id, Message.state == MessageState.DELIVERED)
                .values(state=state)
                .returning(Message)
                .execution_options(synchronize_session="fetch")
            )
        )

    async def end_pending_messages(
        self, session: AsyncSession, state: MessageState
    ) -> list[Message]:
        """Give every pending message its final state, and return those messages."""
        return list(
            await session.scalars(
                update(Message)
                .where(Message.conversation_id == self.id, Message.state == MessageState.PENDING)
                .values(state=state)
                .returning(Message)
            )
        )

    async def is_held(self, session: AsyncSession) -> bool:
        """Whether the chat's turns wait. They wait while a person answers the chat from
        the connection's phone, or after someone removed its connection."""
        if self.connection and not self.connection.is_live:
            return True
        return bool(await self.get_pause_id(session))

    async def get_pause_id(self, session: AsyncSession) -> str | None:
        """The open pause of the conversation, while a person answers it from the phone."""
        return await session.scalar(
            select(workflow_status.c.workflow_uuid).where(
                workflow_status.c.attributes["paused_conversation_id"].as_string() == self.id,
                workflow_status.c.status.in_(("ENQUEUED", "PENDING")),
            )
        )

    async def set_session_file(self, session: AsyncSession, file: File) -> None:
        """Keep the agent's latest session files. The file reaper removes the previous ones."""
        if self.session_file:
            previous = await session.get(FileRecord, self.session_file.id)
            previous.deleted_at = Base.utc_now()
        self.session_file = file


Conversation.cost_usd = column_property(
    select(func.coalesce(func.sum(Turn.cost_usd), 0.0))
    .where(Turn.conversation_id == Conversation.id)
    .correlate_except(Turn)
    .scalar_subquery(),
    deferred=True,
)
Conversation.message_count = column_property(
    select(func.count(Message.id))
    .where(Message.conversation_id == Conversation.id)
    .correlate_except(Message)
    .scalar_subquery()
)
Conversation.last_message_at = column_property(
    func.coalesce(
        select(func.max(Message.created_at))
        .where(Message.conversation_id == Conversation.id)
        .correlate_except(Message)
        .scalar_subquery(),
        Conversation.created_at,
    )
)
# A delivered message is the one the agent is answering now.
Conversation.active_message_id = column_property(
    select(Message.id)
    .where(Message.conversation_id == Conversation.id, Message.state == MessageState.DELIVERED)
    .correlate_except(Message)
    .limit(1)
    .scalar_subquery()
)


class Reminder(Base, Uuid7Pk):
    __tablename__ = "chat_reminders"
    __table_args__ = (
        Index("chat_reminders_account_idx", "account_id", "created_at"),
        Index("chat_reminders_due_idx", "next_send_at"),
    )

    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="CASCADE")
    )
    conversation: Mapped[Conversation] = relationship(
        lazy="joined",
        primaryjoin=(
            "and_(Reminder.conversation_id == Conversation.id, Conversation.deleted_at.is_(None))"
        ),
    )
    # The account that asked for the reminder. Only it lists or cancels the reminder.
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    account: Mapped[Account] = relationship(lazy="joined")
    body: Mapped[str]
    # A cron in the account's timezone. Empty for a reminder that sends once.
    cron: Mapped[str] = mapped_column(default="", server_default=text("''"))
    next_send_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)

    @classmethod
    def create(
        cls,
        session: AsyncSession,
        conversation: Conversation,
        account: Account,
        *,
        body: str,
        send_at: datetime | None = None,
        delay_seconds: int = 0,
        cron: str = "",
    ) -> "Reminder":
        """A reminder that sends once, at ``send_at`` or ``delay_seconds`` from now, or
        again and again on ``cron``."""
        if [bool(send_at), bool(delay_seconds), bool(cron)].count(True) != 1:
            raise ReminderError("Give exactly one of send_at, delay_seconds, and cron.")
        if cron and not croniter.is_valid(cron):
            raise ReminderError(f"'{cron}' is not a cron. Write five fields, such as '0 9 * * 1'.")
        reminder = cls(
            conversation_id=conversation.id,
            account=account,
            body=body,
            cron=cron,
            next_send_at=send_at,
        )
        if cron:
            reminder.next_send_at = reminder.get_next_send_at(Base.utc_now())
        elif delay_seconds:
            reminder.next_send_at = Base.utc_now() + timedelta(seconds=delay_seconds)
        elif not send_at.tzinfo:
            # The agent writes the time that the person said, which is local.
            reminder.next_send_at = send_at.replace(tzinfo=ZoneInfo(account.local_timezone))
        if reminder.next_send_at <= Base.utc_now():
            raise ReminderError("That time is past. Give a later one.")
        session.add(reminder)
        return reminder

    @classmethod
    async def list_due(cls, session: AsyncSession) -> list["Reminder"]:
        """The reminders due now. Their rows stay locked until the caller commits. A slow
        tick and the next one cannot send a reminder twice. Chat order matches agent
        deletion to prevent deadlocks."""
        return list(
            await session.scalars(
                select(cls)
                .where(
                    cls.next_send_at <= Base.utc_now(),
                    cls.conversation.has(Conversation.deleted_at.is_(None)),
                )
                .order_by(cls.conversation_id, cls.next_send_at)
                .with_for_update(of=cls, skip_locked=True)
            )
        )

    @classmethod
    async def list_for_account(cls, session: AsyncSession, account_id: str) -> list["Reminder"]:
        return list(
            await session.scalars(
                select(cls)
                .where(
                    cls.account_id == account_id,
                    cls.conversation.has(Conversation.deleted_at.is_(None)),
                )
                .order_by(cls.created_at.desc(), cls.id.desc())
            )
        )

    @classmethod
    async def get_for_account(
        cls, session: AsyncSession, reminder_id: str, account_id: str
    ) -> "Reminder | None":
        return await session.scalar(
            select(cls).where(
                cls.id == reminder_id,
                cls.account_id == account_id,
                cls.conversation.has(Conversation.deleted_at.is_(None)),
            )
        )

    @property
    def local_next_send_at(self) -> datetime:
        """When the reminder sends next, in the account's timezone."""
        return self.next_send_at.astimezone(ZoneInfo(self.account.local_timezone))

    def get_next_send_at(self, after: datetime) -> datetime:
        """The first time after ``after`` on the reminder's cron, which runs in the
        account's timezone."""
        local = after.astimezone(ZoneInfo(self.account.local_timezone))
        return croniter(self.cron, local).get_next(datetime).astimezone(UTC)

    async def create_message(self, session: AsyncSession) -> Message:
        """Save the reminder as the Bot's message in its conversation. A reminder on a
        cron moves to its next time. Druks deletes one that sends once."""
        message = await self.conversation.create_message(
            session, self.body, role=MessageRole.ASSISTANT
        )
        if self.cron:
            self.next_send_at = self.get_next_send_at(Base.utc_now())
        else:
            await session.delete(self)
        return message


class Automation(Model, Uuid7Pk):
    """A sender on a channel with no person behind it, such as another app's bot or a
    workflow. Its messages reach the default account's agent once an admin accepts it."""

    __tablename__ = "chat_automations"
    __table_args__ = (
        Index("chat_automations_source_idx", "connection_id", "source_id", unique=True),
    )

    # The channel connection that the automation writes on.
    connection_id: Mapped[str] = mapped_column(ForeignKey("vault.id", ondelete="CASCADE"))
    # The automation's id at its source.
    source_id: Mapped[str]
    name: Mapped[str]
    is_accepted: Mapped[bool] = mapped_column(default=False)
    # The automation's first message, as the source sent it. It waits here for an admin.
    first_message: Mapped[dict]

    @classmethod
    async def list_for_connection(
        cls, session: AsyncSession, connection_id: str
    ) -> list["Automation"]:
        return list(
            await session.scalars(
                select(cls).where(cls.connection_id == connection_id).order_by(cls.name)
            )
        )
