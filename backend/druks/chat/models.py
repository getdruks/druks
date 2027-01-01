import json
from collections.abc import AsyncIterator, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import sqlalchemy
from croniter import CroniterBadDateError, croniter
from pydantic import ValidationError
from sqlalchemy import ForeignKey, Index, func, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import (
    Mapped,
    QueryableAttribute,
    aliased,
    column_property,
    load_only,
    mapped_column,
    relationship,
)

from druks import ui
from druks.accounts.context import current_account_id, current_key_scope
from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.core.models import SoftDelete, Uuid7Pk, uuid7_str
from druks.durable.constants import TASK_QUEUE
from druks.durable.dbos_state import workflow_status
from druks.durable.enums import ACTIVE_STATES
from druks.exceptions import ObjectNotFound, PermissionDenied
from druks.files import FileField
from druks.files.datastructures import File
from druks.files.models import FileRecord
from druks.lessons.enums import LessonState
from druks.mcp.constants import DRUKS_SERVER_NAME
from druks.mcp.models import McpServer
from druks.models import Base, Model
from druks.notifications.models import Notification
from druks.redis import get_client
from druks.registry import channel_registry, get_app, service_registry
from druks.sandbox.constants import SANDBOX_HOST_LEASE_SECONDS
from druks.secrets.models import VaultSecret
from druks.user_settings.models import InstallationSettings

from .bots.constants import THREAD_TOOLS
from .constants import (
    CANCEL_TURNS_WORKFLOW,
    CONNECT_TOOL,
    EVENTS_KEY,
    LESSON_QUESTIONS,
    LESSON_REVIEW_CUT_MARKER,
    LESSON_REVIEW_EARLIER_MESSAGES,
    LESSON_REVIEW_MESSAGE_CHARS,
    LESSON_REVIEW_NEW_MESSAGES,
    MODEL_CARD_PAGE,
    ONBOARDING_STEPS,
    ONBOARDING_TITLE,
    ONE_PER_THREAD,
    SENT_PIECES_SECONDS,
    SHOWN_PAGE_ADDRESS,
    TEAMMATE_ONBOARDING_STEPS,
    TEAMMATE_WELCOME_MESSAGE,
    TOOLS_CARD_PAGE,
    WELCOME_MESSAGE,
)
from .enums import ConversationKind, ConversationSource, MessageRole, MessageState
from .exceptions import ReminderError
from .schemas import TASK_SERVICES, TASK_SETTINGS, TaskService, TaskSetting

if TYPE_CHECKING:
    from druks.agents.models import Agent
    from druks.lessons.models import Lesson

    from .channels.base import Channel


class Message(Base, Uuid7Pk):
    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("chat_messages_conversation_idx", "conversation_id", "created_at"),
        Index("chat_messages_file_idx", "file", postgresql_where=text("file IS NOT NULL")),
        Index(
            "chat_messages_subscription_delivered_idx",
            "subscription_id",
            "delivered_at",
            postgresql_where=text("model IS NOT NULL"),
        ),
        Index(
            "chat_messages_turn_finished_idx",
            "turn_finished_at",
            postgresql_where=text("turn_finished_at IS NOT NULL"),
        ),
        Index(
            "chat_messages_lesson_idx", "lesson_id", postgresql_where=text("lesson_id IS NOT NULL")
        ),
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
    # The harness that wrote a reply, whose ACP adapter gave the tool calls their shape, or
    # that ran the turn that answered the message.
    harness: Mapped[str | None]
    # The question that a reply asks: its prompt, and its choices or its fields. The web
    # chat draws it for a web conversation. A channel draws its own.
    question: Mapped[dict | None] = mapped_column(JSONB, default=None)
    # What the reply asks the person to start: each tool, with its arguments.
    unconfirmed_starts: Mapped[list[dict] | None] = mapped_column(JSONB(none_as_null=True))
    # The lesson that the reply refers to.
    lesson_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_lessons.id", ondelete="SET NULL"), default=None
    )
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
    # The cost in dollars of the turn that answered the message.
    cost_usd: Mapped[float] = mapped_column(default=0.0, server_default=text("0"))
    # The number of tokens of the turn that answered the message.
    token_count: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    # Those tokens by kind, in the shape of normalize_token_usage.
    token_usage: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    # The model and the subscription that ran the turn that answered the message. The usage
    # page puts the turn's cost under the model's provider and the subscription's account.
    # A turn with a model and no subscription ran on an API key. A pending message has none.
    model: Mapped[str | None]
    subscription_id: Mapped[str | None] = mapped_column(ForeignKey("vault.id", ondelete="RESTRICT"))
    # The ids of the lessons that the turn which answered the message read.
    lessons_used: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    # A turn starts when Druks delivers its messages, and finishes when the agent settles.
    delivered_at: Mapped[datetime | None]
    turn_finished_at: Mapped[datetime | None]

    @classmethod
    def select_open_questions(cls, account_id: str) -> sqlalchemy.Select:
        """The questions that the agents of the account's web chats asked, each with its
        chat, newest first. A later message that the person wrote answers a question. So
        does a decision on the lesson that the question is about."""
        # Lesson imports Agent, which imports this module.
        from druks.lessons.models import Lesson  # noqa: PLC0415

        answer = aliased(cls)
        pending = select(Lesson.id).where(
            Lesson.state.in_((LessonState.UNSENT, LessonState.PROPOSED))
        )
        return (
            select(cls, Conversation)
            .join(Conversation, Conversation.id == cls.conversation_id)
            .where(
                # A message with no question can hold the JSON null.
                cls.question["question"].as_string().is_not(None),
                sqlalchemy.or_(cls.lesson_id.is_(None), cls.lesson_id.in_(pending)),
                Conversation.account_id == account_id,
                Conversation.source == ConversationSource.WEB,
                Conversation.kind != ConversationKind.PREVIEW,
                Conversation.is_active,
                Conversation.in_current_scope(),
                ~select(answer.id)
                .where(
                    answer.conversation_id == cls.conversation_id,
                    answer.role == MessageRole.USER,
                    # Druks writes its own notes to a chat as messages of the person.
                    answer.is_internal.is_(False),
                    tuple_(answer.created_at, answer.id) > tuple_(cls.created_at, cls.id),
                )
                .exists(),
            )
            .order_by(cls.created_at.desc(), cls.id.desc())
        )

    async def get_reply_before(self, session: AsyncSession) -> "Message | None":
        """The message right before this one. A note that Druks wrote for the agent does
        not count."""
        return await session.scalar(
            select(Message)
            .where(
                Message.conversation_id == self.conversation_id,
                Message.is_internal.is_(False),
                tuple_(Message.created_at, Message.id) < (self.created_at, self.id),
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )

    @property
    def asks(self) -> bool:
        """Whether the person's next message answers the reply."""
        return bool(self.question or self.unconfirmed_starts)

    async def get_unconfirmed_starts(self, session: AsyncSession) -> list[dict]:
        """What this message can confirm: the starts of the reply right before it."""
        reply = await self.get_reply_before(session)
        return (reply and reply.unconfirmed_starts) or []

    @property
    def answer(self) -> str:
        """The text after the agent's last tool call. The text before it is the agent's
        notes."""
        start = max((call["textOffset"] for call in self.tool_calls), default=0)
        return self.body[start:]

    async def iter_unsent_pieces(self, size: int) -> AsyncIterator[str]:
        """The pieces of the answer, ``size`` characters each, from the first piece that the
        channel has not taken. A piece counts as taken when the channel asks for the next
        one. So a send that runs again after a refusal posts no piece twice."""
        key = f"chat:{self.conversation_id}:sent-pieces:{self.id}"
        redis = get_client()
        taken_count = int(await redis.get(key) or 0)
        for start in range(taken_count * size, len(self.answer), size):
            yield self.answer[start : start + size]
            await redis.set(key, start // size + 1, ex=SENT_PIECES_SECONDS)

    def get_choice(self, question: dict) -> dict | None:
        """The choice that the person's message picks, by its label or its number."""
        answer = self.body.strip().casefold().removesuffix(".")
        for number, choice in enumerate(question["choices"], start=1):
            if answer in (choice["label"].casefold(), str(number)):
                return choice

    async def list_asked_lessons(self, session: AsyncSession, account_id: str) -> list["Lesson"]:
        """The lessons of ``account_id``'s corrections that the replies since the person's
        previous message ask about, newest first. A newer reply that asks something else
        takes the answer."""
        # Lesson imports Agent, which imports this module.
        from druks.lessons.models import Lesson  # noqa: PLC0415

        position = tuple_(Message.created_at, Message.id)
        written = select(Message.created_at, Message.id).where(
            Message.conversation_id == self.conversation_id,
            Message.role == MessageRole.USER,
            ~Message.is_internal,
            position < (self.created_at, self.id),
        )
        before = (
            await session.execute(
                written.order_by(Message.created_at.desc(), Message.id.desc()).limit(1)
            )
        ).first()
        replies = select(Message).where(
            Message.conversation_id == self.conversation_id,
            Message.role == MessageRole.ASSISTANT,
            ~Message.is_internal,
            position < (self.created_at, self.id),
        )
        if before:
            replies = replies.where(position > tuple(before))
        lessons = []
        for reply in await session.scalars(
            replies.order_by(Message.created_at.desc(), Message.id.desc())
        ):
            if not reply.lesson_id and reply.asks:
                break
            lesson = reply.lesson_id and await session.get(Lesson, reply.lesson_id)
            # A reply that asks nothing counts when it refused an answer: the next message
            # can still answer.
            if lesson and lesson.corrected_by == account_id and (reply.question or reply.reply_to):
                lessons.append(lesson)
        return lessons

    def answers_lesson_question(self, lessons: Sequence["Lesson"]) -> bool:
        """Whether the message picks a choice of a question about one of ``lessons``."""
        return bool(lessons) and any(self.get_choice(question) for question in LESSON_QUESTIONS)

    @property
    def review_text(self) -> str:
        """What a review reads of the message. A long text keeps its head and its tail, so
        that a correction after a pasted log stays."""
        text = self.answer
        if self.role == MessageRole.USER:
            text = "\n\n".join(filter(None, (self.body, self.transcript)))
        if len(text) > LESSON_REVIEW_MESSAGE_CHARS:
            kept = (LESSON_REVIEW_MESSAGE_CHARS - len(LESSON_REVIEW_CUT_MARKER)) // 2
            return f"{text[:kept]}{LESSON_REVIEW_CUT_MARKER}{text[-kept:]}"
        return text

    def get_text_and_tool_calls(self, events: list[dict]) -> tuple[str, list[dict]]:
        """What the agent wrote and the tool calls that it made in the turn of this message,
        out of the bridge ``events``."""
        text = ""
        tool_calls: dict[str, dict] = {}
        for event in events:
            if event["messageId"] == self.id:
                update = event["notification"]["update"]
                update_type = update["sessionUpdate"]
                call = tool_calls.get(update.get("toolCallId"))
                if update_type == "agent_message_chunk" and update["content"]["type"] == "text":
                    text += update["content"]["text"]
                elif update_type == "tool_call":
                    tool_calls[update["toolCallId"]] = {**update, "textOffset": len(text)}
                # The adapter can finish an earlier turn's tool call after a Stop.
                elif update_type == "tool_call_update" and call:
                    call.update(
                        {
                            key: value
                            for key, value in update.items()
                            # ast-grep-ignore: rule-2
                            if value is not None or key in ("rawInput", "rawOutput")
                        }
                    )
        return text, list(tool_calls.values())

    async def get_live_text_and_tool_calls(self) -> tuple[str, list[dict]]:
        """What the live events hold of the turn of this message."""
        entries = await get_client().xrange(EVENTS_KEY.format(conversation_id=self.conversation_id))
        events = [json.loads(fields[b"event"]) for _cursor, fields in entries]
        # The live stream also holds the page's own entries, such as messages and cost.
        return self.get_text_and_tool_calls([event for event in events if event["type"] == "event"])

    def get_tool_arguments(self, tool: str) -> dict:
        """The arguments of the reply's last call to the Druks tool ``tool``, also of a call
        that Druks refused. Empty when the reply made no such call."""
        # The harnesses load this module through the notification outbox.
        from druks.harnesses.registry import get_harness  # noqa: PLC0415

        calls = []
        if self.harness:
            calls = get_harness(self.harness).list_mcp_arguments(
                self.tool_calls, DRUKS_SERVER_NAME, tool
            )
        return calls[-1] if calls else {}

    def get_outside_read(self, servers: list[str]) -> dict | None:
        """The reply's first tool call that read outside content. ``servers`` names the MCP
        servers other than Druks' own."""
        # The browser package loads the agents, which load this module.
        from druks.browser.constants import NAVIGATE_TOOL  # noqa: PLC0415

        # The harnesses load this module through the notification outbox.
        from druks.harnesses.registry import get_harness  # noqa: PLC0415

        harness = get_harness(self.harness)
        for call in self.tool_calls:
            read = {"title": call.get("title") or "", "input": call.get("rawInput")}
            for server in servers:
                for tool, _ in harness.list_mcp_calls([call], server):
                    return {"server": server, "tool": tool, **read}
            for tool, _ in harness.list_mcp_calls([call], DRUKS_SERVER_NAME):
                if tool == NAVIGATE_TOOL or tool in THREAD_TOOLS:
                    return {"server": DRUKS_SERVER_NAME, "tool": tool, **read}
            if tool := harness.get_web_tool(call):
                return {"server": None, "tool": tool, **read}

    @property
    def task_services(self) -> list[TaskService]:
        """The services of the reply's tools card: what its last chat_connect call named.
        Empty when the reply made no such call. An adapter reports the call, so it is also
        empty when the call does not have the shape that the tool takes."""
        with suppress(ValidationError):
            return TASK_SERVICES.validate_python(
                self.get_tool_arguments(CONNECT_TOOL).get("services")
            )
        return []

    @property
    def task_settings(self) -> list[TaskSetting]:
        """The settings of the reply's tools card: what its last chat_connect call named.
        Empty when the call named none, or when they do not have the shape that the tool
        takes."""
        with suppress(ValidationError):
            return TASK_SETTINGS.validate_python(
                self.get_tool_arguments(CONNECT_TOOL).get("settings")
            )
        return []

    @property
    def browser_host(self) -> str:
        """The host of the page that the reply's browser card is about: the page of its
        last browser_sign_in call, or else of its last browser_navigate call, also of a call
        that Druks refused. An address that is not an http or https page does not count:
        each tool refuses it before it looks for a profile. Empty when the reply has no
        such page."""
        # The browser package loads the agents, which load this module.
        from druks.browser.constants import NAVIGATE_TOOL, SIGN_IN_TOOL  # noqa: PLC0415

        for tool in (SIGN_IN_TOOL, NAVIGATE_TOOL):
            url = str(self.get_tool_arguments(tool).get("url", ""))
            address = urlsplit(url)
            # Each tool refuses a backslash too: a browser and urlsplit read it differently.
            if address.scheme in ("http", "https") and address.hostname and "\\" not in url:
                return address.hostname
        return ""

    @property
    def answer_blocks(self) -> list[dict]:
        """The answer as druks.ui blocks, as JSON: its text, then the blocks that the reply
        shows."""
        text = ui.Markdown(self.answer).model_dump(mode="json", by_alias=True)
        return [text, *(self.blocks or [])]

    @classmethod
    async def get_for_source_id(cls, session: AsyncSession, source_id: str) -> "Message | None":
        return await session.scalar(select(cls).where(cls.source_id == source_id))

    def save_turn_usage(
        self,
        *,
        cost_usd: float,
        token_usage: dict[str, int] | None,
        token_count: int,
        harness: str,
    ) -> None:
        """Keep the usage of the turn that answered the message. ``token_count`` counts only
        when the bridge reported no tokens by kind, as a bridge of an older Druks does."""
        self.cost_usd, self.token_usage = cost_usd, token_usage
        self.token_count = token_usage["total_tokens"] if token_usage else token_count
        # A bridge that has started no session names no harness.
        self.harness = harness or None
        self.turn_finished_at = Base.utc_now()

    async def mark_delivered(self, session: AsyncSession) -> bool:
        """Mark the message delivered, unless a Stop cancelled it first."""
        result = await session.execute(
            update(Message)
            .where(
                Message.id == self.id,
                Message.state.in_((MessageState.PENDING, MessageState.DEFERRED)),
                Message.conversation_id.in_(select(Conversation.id).where(Conversation.is_active)),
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


class Conversation(Base, Uuid7Pk, SoftDelete):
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
            postgresql_where=text(ONE_PER_THREAD),
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "chat_conversations_agent_idx",
            "agent_id",
            postgresql_where=text("agent_id IS NOT NULL"),
        ),
        Index(
            "chat_conversations_room_idx",
            "room_conversation_id",
            postgresql_where=text("room_conversation_id IS NOT NULL"),
        ),
        Index(
            "chat_conversations_onboarding_idx",
            "account_id",
            unique=True,
            postgresql_where=text("kind = 'onboarding' AND deleted_at IS NULL"),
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
    # thread or a Telegram topic. Empty for a direct chat outside a thread. Only the
    # channel that wrote the value reads what is inside it.
    thread_id: Mapped[str] = mapped_column(default="", server_default=text("''"))
    title: Mapped[str | None]
    is_pinned: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    # Off when the untagged replies of the person in the thread reach its agent: the
    # person asked for that, or Druks made the conversation for a workflow.
    is_tag_required: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    kind: Mapped[str] = mapped_column(
        default=ConversationKind.DEFAULT, server_default=text("'default'")
    )
    session_file: Mapped[File | None] = FileField()
    # The saved agent that answers instead of the Bot.
    agent_id: Mapped[str | None] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    agent: Mapped["Agent | None"] = relationship(lazy="joined")
    # The conversation at the top of the room where this one reports: a run that a schedule
    # starts for a room has a conversation of its own, so that it has its own thread there.
    room_conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="CASCADE")
    )
    # The newest message that the last review read. The key closes a cycle with the
    # messages, so create_all adds it after the tables.
    reviewed_message_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "chat_messages.id",
            ondelete="SET NULL",
            use_alter=True,
            name="chat_conversations_reviewed_message_id_fkey",
        ),
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(default=Base.utc_now)
    messages: Mapped[list[Message]] = relationship(
        secondary=lambda: shown_conversations,
        primaryjoin=lambda: Conversation.is_shown_in(Conversation.id),
        secondaryjoin=lambda: Message.conversation_id == shown_conversations.c.id,
        order_by=(Message.created_at, Message.id),
        viewonly=True,
    )

    @property
    def channel(self) -> "type[Channel] | None":
        """The channel that the conversation arrives through. A web conversation has none."""
        return channel_registry.get(self.source)

    @property
    def is_web_workflow(self) -> bool:
        """Whether Druks made the conversation for a workflow, in the web chat. Only a
        notification calls its person there."""
        return self.kind == ConversationKind.WORKFLOW and self.source == ConversationSource.WEB

    @property
    def has_reader(self) -> bool:
        """Whether its person reads what a workflow reports here. Nobody reads a deleted
        conversation, or a web chat that Druks made for a workflow, so such a report
        also goes where the notifications of the account go."""
        return self.is_active and not self.is_web_workflow

    @property
    def workflows_need_confirmation(self) -> bool:
        """Whether the person confirms each workflow that the agent starts. The outside people
        of an app's Bot confirm none."""
        channel = self.channel
        return self.account.kind == AccountKind.OPERATOR and (
            not channel or (channel.has_turns and channel.workflows_need_confirmation)
        )

    @property
    def has_lesson_reviews(self) -> bool:
        """An operator's active conversation with a saved agent that the operator can still
        see. On a public number, every outside person writes under one bot account."""
        return bool(
            self.is_active
            and self.agent
            and self.kind != ConversationKind.PREVIEW
            and self.account.kind == AccountKind.OPERATOR
            and self.agent.is_visible_to(self.account)
        )

    @property
    def channel_title(self) -> str | None:
        """The channel as a person reads it. A web conversation has none."""
        return self.channel.service.title if self.channel else None

    @property
    def has_cards(self) -> bool:
        """Whether a reply can show a card with buttons, such as the browser card: a chat
        that the person writes in. The web chat draws the card. A channel draws none, so
        its person answers the card in the web chat, which shows the same chat."""
        return self.kind in (
            ConversationKind.DEFAULT,
            ConversationKind.WORKFLOW,
            ConversationKind.ONBOARDING,
        )

    @hybrid_property
    def scoped_to(self) -> str:
        """The scope of the box that the conversation runs in. A person has one box for
        each agent that they talk to, and one for their chats with the Bot."""
        if self.agent_id:
            return f"agent:{self.agent_id}"
        return "chat"

    @scoped_to.inplace.expression
    @classmethod
    def _scoped_to(cls) -> sqlalchemy.ColumnElement[str]:
        return sqlalchemy.case(
            (cls.agent_id.is_(None), "chat"), else_=func.concat("agent:", cls.agent_id)
        )

    def get_turn_sandboxes_key(self) -> str:
        """The Redis hash that names the box of each running turn of the account in this
        scope: the host id by the conversation's id."""
        return f"chat:{self.account_id}:{self.scoped_to}:turn-sandboxes"

    @classmethod
    def in_current_scope(cls) -> sqlalchemy.ColumnElement[bool]:
        """The conversations that the request can act in. A request with the key of a box
        finds only its account's conversations in that box. It still finds those of
        another account that its account reaches, such as the direct chats of a number
        that it administers. A request with no such key finds every conversation."""
        key_scope = current_key_scope.get()
        if key_scope:
            return sqlalchemy.or_(
                cls.account_id != current_account_id.get(), cls.scoped_to == key_scope
            )
        return sqlalchemy.true()

    @property
    def admin_account_id(self) -> str | None:
        """The admin account of the app connection that the conversation arrives on."""
        if self.connection and "admin" in self.connection.identity:
            return self.connection.identity["admin"]["account_id"]
        return

    def is_answerable_by(self, account_id: str | None) -> bool:
        """Whether the account may answer a question that the conversation's run asks.
        On a connection with an admin, only its admin may."""
        if self.kind == ConversationKind.PREVIEW:
            return account_id == self.account_id
        if admin_account_id := self.admin_account_id:
            return account_id == admin_account_id
        return True

    @staticmethod
    def is_shown_in(
        conversation_id: str | sqlalchemy.ColumnElement[str],
    ) -> sqlalchemy.ColumnElement[bool]:
        """Whether the conversation with the id ``conversation_id`` shows the messages of a
        row of ``shown_conversations``: its own and, at the top of a room, those of each run
        that reports there."""
        return sqlalchemy.or_(
            shown_conversations.c.id == conversation_id,
            shown_conversations.c.room_conversation_id == conversation_id,
        )

    @classmethod
    def select_shown_ids(
        cls, conversation_id: str | sqlalchemy.ColumnElement[str]
    ) -> sqlalchemy.Select:
        """The conversations whose messages the conversation shows."""
        return select(shown_conversations.c.id).where(cls.is_shown_in(conversation_id))

    @classmethod
    def is_written_in(cls) -> sqlalchemy.ColumnElement[bool]:
        """Whether the person wrote in the conversation."""
        return (
            select(Message.id)
            .where(
                Message.conversation_id == cls.id,
                Message.role == MessageRole.USER,
                Message.is_internal.is_(False),
            )
            .exists()
        )

    @classmethod
    def is_report_only(cls) -> sqlalchemy.ColumnElement[bool]:
        """Whether the conversation holds only what a run reports in a room. Its person reads
        that in the chat of the room, so it is no chat of its own until they write in it."""
        return sqlalchemy.and_(cls.room_conversation_id.is_not(None), ~cls.is_written_in())

    async def publish(self, event: dict) -> None:
        """Send a live event to the open pages of the conversation, and to those of the room
        where it reports."""
        async with get_client().pipeline(transaction=True) as transaction:
            for conversation_id in filter(None, (self.id, self.room_conversation_id)):
                key = EVENTS_KEY.format(conversation_id=conversation_id)
                transaction.xadd(key, {"event": json.dumps(event)})
                transaction.expire(key, SANDBOX_HOST_LEASE_SECONDS)
            await transaction.execute()

    async def reset_live_stream(self) -> None:
        """Drop the live events; open pages reload the saved messages."""
        await get_client().delete(EVENTS_KEY.format(conversation_id=self.id))
        await self.publish({"type": "messages"})

    @classmethod
    async def get_or_none(
        cls, session: AsyncSession, conversation_id: str
    ) -> "Conversation | None":
        """The active conversation with an id that a request gives, when the request can
        act in it, or None."""
        return await session.scalar(
            select(cls).where(cls.id == conversation_id, cls.is_active, cls.in_current_scope())
        )

    @classmethod
    async def get_locked(cls, session: AsyncSession, conversation_id: str) -> "Conversation":
        """The conversation, read again under a share lock. A delete waits for the lock, so
        what the caller writes for an active conversation commits before the delete."""
        return await session.get_one(
            cls, conversation_id, with_for_update={"read": True, "of": cls}, populate_existing=True
        )

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        *,
        account_id: str,
        body: str | None = None,
        agent_id: str | None = None,
    ) -> "Conversation":
        """A new web conversation with an optional first message."""
        if agent_id:
            # Agent imports the conversation models.
            from druks.agents.models import Agent  # noqa: PLC0415

            if not await session.scalar(
                select(Agent.id)
                .where(Agent.id == agent_id, Agent.is_active)
                .with_for_update(read=True)
            ):
                raise PermissionDenied(
                    "This agent was deleted. Start a new chat with another agent."
                )
        conversation = cls(account_id=account_id, agent_id=agent_id)
        session.add(conversation)
        await session.flush()
        # ast-grep-ignore: rule-2 -- A message with only a file has an empty body.
        if body is not None:
            await conversation.create_message(session, body)
        return conversation

    async def create_run_conversation(
        self, session: AsyncSession, *, conversation_id: str, title: str
    ) -> None:
        """The conversation of one run that reports in this room, with the same person and
        agent. It is at the top of the room until its first message starts its thread."""
        session.add(
            Conversation(
                id=conversation_id,
                account_id=self.account_id,
                source=self.source,
                connection_id=self.connection_id,
                user_id=self.user_id,
                agent_id=self.agent_id,
                thread_id=self.thread_id,
                room_conversation_id=self.id,
                title=title,
                kind=ConversationKind.WORKFLOW,
            )
        )
        await session.flush()

    def start_thread(self, message_id: str) -> None:
        """Make the first message of a run in a room the start of the run's thread."""
        if self.room_conversation_id and ":" not in self.thread_id:
            self.thread_id = message_id

    @classmethod
    async def create_onboarding(cls, session: AsyncSession, *, account_id: str) -> "Conversation":
        """Set up Druks for a new operator, pinned in Chat. Druks writes the welcome itself,
        with the model card. No turn starts. A teammate's welcome reads the services
        through ``db_session()``. The caller binds it to ``session``."""
        account = await session.get(Account, account_id)
        if account.is_default:
            welcome = WELCOME_MESSAGE
        else:
            services = [
                service.title for service in service_registry.all() if await service.is_connected()
            ]
            apps = [
                app.title
                for app in await account.list_usable_apps()
                if app.description and not app.builtin
            ]
            welcome = TEAMMATE_WELCOME_MESSAGE.format(
                services=cls._get_welcome_line("Druks is connected to", services),
                apps=cls._get_welcome_line("You can use", apps),
            )
        conversation = cls(
            account=account,
            title=ONBOARDING_TITLE,
            is_pinned=True,
            kind=ConversationKind.ONBOARDING,
        )
        session.add(conversation)
        await session.flush()
        await conversation.create_message(
            session, welcome, role=MessageRole.ASSISTANT, shown_page=MODEL_CARD_PAGE
        )
        return conversation

    @staticmethod
    def _get_welcome_line(text: str, names: list[str]) -> str:
        if len(names) > 1:
            return f"- {text} {', '.join(names[:-1])} and {names[-1]}.\n"
        if names:
            return f"- {text} {names[0]}.\n"
        return ""

    @classmethod
    async def get_onboarding(cls, session: AsyncSession, account_id: str) -> "Conversation | None":
        """The account's Set up Druks."""
        return await session.scalar(
            select(cls).where(
                cls.account_id == account_id,
                cls.kind == ConversationKind.ONBOARDING,
                cls.is_active,
            )
        )

    @property
    def onboarding_steps(self) -> int:
        if self.account.is_default:
            return ONBOARDING_STEPS
        return TEAMMATE_ONBOARDING_STEPS

    async def get_onboarding_steps_done(self, session: AsyncSession) -> int:
        """How many steps of Set up Druks are done. A step is done when its fact holds or a
        later step is done."""
        # The durable models load the chat package, and so this module, before Run exists.
        # The harness config loads this module through the notification outbox.
        from druks.durable.models import Run  # noqa: PLC0415
        from druks.harnesses.config import get_agent_execution, has_credential  # noqa: PLC0415

        # The last step: a run started from the conversation, in any state. The tools step is
        # done only with it. A teammate's step of the first job is done only with it too.
        if await session.scalar(select(Run.id).where(Run.conversation_id == self.id).limit(1)):
            return self.onboarding_steps
        # The first person's second step, a first job, is done when a reply shows the tools
        # card.
        if self.account.is_default and await session.scalar(
            select(Message.id)
            .where(
                Message.conversation_id == self.id,
                Message.shown_page.startswith(f"{TOOLS_CARD_PAGE}/"),
            )
            .limit(1)
        ):
            return 2
        # Step 1: the Chat Bot, the agent of Set up Druks, has a credential for the person.
        settings = await InstallationSettings.get_or_create(session)
        _, model, billing = await get_agent_execution(
            session,
            get_app("chat").bot.id,
            self.account_id,
            settings=settings,
            subscription_provider=self.account.chat_subscription,
        )
        if await has_credential(session, model, billing, account_id=self.account_id):
            # A teammate can have the credential before they come, as the team's key. So their
            # step also needs a message after the welcome: the model message, which Use this
            # or a connect writes, or their own.
            await session.refresh(self, ["message_count"])
            if self.account.is_default or self.message_count > 1:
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
                .where(Agent.id == agent_id, Agent.is_active)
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
                index_where=text(ONE_PER_THREAD),
            )
        )
        conversation = await session.scalar(
            select(cls).where(
                cls.is_active,
                cls.connection_id == connection.id,
                cls.account_id == account_id,
                cls.user_id == user_id,
                cls.thread_id == thread_id,
                cls.agent_id.is_not_distinct_from(agent_id),
                # A run that posted nothing yet has the address of its room.
                sqlalchemy.or_(cls.room_conversation_id.is_(None), cls.thread_id.contains(":")),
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
        conversation that a person last wrote in there, on the channel. In a thread where
        no person wrote to an agent, the agent of the run that reports there, or else the
        agent whose message starts the thread. A conversation with the Bot owns nothing."""
        from druks.agents.models import Agent  # noqa: PLC0415

        agents = (
            select(Agent)
            .join(cls, cls.agent_id == Agent.id)
            .where(cls.is_active, cls.connection_id == connection.id, Agent.is_active)
        )
        authors = agents.join(Message, Message.conversation_id == cls.id)
        return (
            await session.scalar(
                authors.where(
                    cls.thread_id == thread_id,
                    # Only what a person wrote on the channel has their role and a source
                    # id. An agent's reply has another role. A click on a button, a run's
                    # report and a message from the dashboard have no source id.
                    Message.role == MessageRole.USER,
                    Message.source_id.is_not(None),
                )
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(1)
            )
            # A question or a status can start the thread of a run, and neither is a message.
            or await session.scalar(
                agents.where(cls.thread_id == thread_id, cls.room_conversation_id.is_not(None))
            )
            # On Slack, a thread's id is the source id of the message that starts it.
            or await session.scalar(authors.where(Message.source_id == thread_id))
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
        choice is theirs for the thread. Druks requires no tag once any of their
        conversations there holds it off."""
        has_optional_tag = await session.scalar(
            select(cls.id)
            .where(
                cls.is_active,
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
                Conversation.is_active,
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
                cls.is_active,
                cls.connection_id == connection.id,
                cls.account_id == account_id,
                cls.thread_id == thread_id,
            )
            .limit(1)
        )

    @classmethod
    def is_visible_to(cls, account: Account) -> sqlalchemy.ColumnElement[bool]:
        """The account's own conversations. A number's admin also has the direct chats
        of everyone who wrote to the number."""
        is_own = cls.account_id == account.id
        if account.kind == AccountKind.BOT_ADMIN:
            admin_numbers = select(cls.connection_id).where(is_own, cls.is_active)
            direct_chats = sqlalchemy.and_(
                cls.connection_id.in_(admin_numbers), cls.thread_id == ""
            )
            return sqlalchemy.or_(is_own, direct_chats)
        return is_own

    async def create_message(
        self,
        session: AsyncSession,
        body: str,
        *,
        role: MessageRole = MessageRole.USER,
        reply_to: Message | None = None,
        tool_calls: list[dict] | None = None,
        harness: str | None = None,
        question: dict | None = None,
        blocks: list[dict] | None = None,
        shown_page: str | None = None,
        lesson_id: str | None = None,
        is_internal: bool = False,
        source_id: str | None = None,
        file: File | None = None,
        transcript: str = "",
        state: MessageState = MessageState.PENDING,
    ) -> Message:
        """A message in the conversation. The person's message starts in ``state``:
        pending, or deferred when it waits for a turn that another message starts.
        ``shown_page`` is the address of an app page."""
        if not (await Conversation.get_locked(session, self.id)).is_active:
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
            harness=harness,
            question=question,
            blocks=blocks,
            shown_page=shown_page,
            lesson_id=lesson_id,
            is_internal=is_internal,
            source_id=source_id,
            file=file,
            transcript=transcript,
        )
        session.add(message)
        # The message box of Set up Druks opens only when a model runs the person's chats,
        # and Druks writes the model message then. So either message ends the step that
        # Set up Druks requires.
        if (
            self.kind == ConversationKind.ONBOARDING
            and role == MessageRole.USER
            and not self.account.onboarded_at
        ):
            self.account.onboarded_at = Base.utc_now()
        await session.flush()
        return message

    @classmethod
    async def get_for_account(
        cls,
        session: AsyncSession,
        conversation_id: str,
        account: Account,
        *,
        include_deleted: bool = False,
    ) -> "Conversation | None":
        statement = select(cls).where(
            cls.id == conversation_id, cls.is_visible_to(account), cls.in_current_scope()
        )
        if not include_deleted:
            statement = statement.where(cls.is_active)
        return await session.scalar(statement)

    @classmethod
    async def get_for_file(cls, session: AsyncSession, file_id: str) -> "Conversation | None":
        """The conversation that holds the file, on a message or as its saved session files.
        A deleted conversation still holds its files."""
        file = File(id=file_id)
        return await session.scalar(
            select(cls)
            .where(
                sqlalchemy.or_(
                    cls.session_file == file,
                    cls.id.in_(select(Message.conversation_id).where(Message.file == file)),
                )
            )
            .limit(1)
        )

    async def delete(self) -> None:
        # The engine and outbox import Conversation.
        from druks.durable.engine import enqueue_in_transaction  # noqa: PLC0415
        from druks.notifications.outbox import close_questions  # noqa: PLC0415

        session = self.session
        if not await session.scalar(
            select(Conversation.id)
            .where(Conversation.id == self.id, Conversation.is_active)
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
        if self.kind == ConversationKind.PREVIEW:
            await self.cancel_runs(failure="The preview was deleted.")

    async def cancel_runs(self, *, failure: str) -> None:
        # The durable layer imports the chat models.
        from druks.durable.models import Run  # noqa: PLC0415

        for run in await self.session.scalars(
            select(Run).where(Run.conversation_id == self.id, Run.state.in_(ACTIVE_STATES))
        ):
            await run.cancel(failure=failure, is_operator_stop=True)

    @classmethod
    def current_for_agent(cls, account_id: str, agent_id: str) -> sqlalchemy.Select:
        """The newest web chat that this person started with the agent."""
        return (
            select(cls)
            .where(
                cls.account_id == account_id,
                cls.agent_id == agent_id,
                cls.is_active,
                cls.kind == ConversationKind.DEFAULT,
                cls.source == ConversationSource.WEB,
            )
            .order_by(cls.created_at.desc(), cls.id.desc())
            .limit(1)
        )

    @classmethod
    async def list_for_agent(
        cls, session: AsyncSession, account_id: str, agent_id: str
    ) -> list[dict]:
        """The chats of this person with the agent, newest first, each with the last reply."""
        current_id = (
            cls.current_for_agent(account_id, agent_id)
            .with_only_columns(cls.id)
            .correlate(None)
            .scalar_subquery()
        )
        last_reply = (
            select(Message.id)
            .where(
                Message.conversation_id == cls.id,
                Message.role == MessageRole.ASSISTANT,
                Message.is_internal.is_(False),
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
            .correlate(cls)
            .scalar_subquery()
        )
        reply = aliased(Message, name="reply")
        chats = await session.execute(
            select(
                cls.id,
                cls.title,
                cls.source,
                cls.last_message_at.label("last_message_at"),
                func.coalesce(cls.id == current_id, False).label("is_current"),
                reply,
            )
            .outerjoin_from(cls, reply, reply.id == last_reply)
            .options(load_only(reply.body, reply.tool_calls))
            .where(
                cls.account_id == account_id,
                cls.agent_id == agent_id,
                cls.is_active,
                cls.kind.not_in([ConversationKind.SCHEDULE, ConversationKind.PREVIEW]),
                ~cls.is_report_only(),
            )
            .order_by(cls.created_at.desc(), cls.id.desc())
        )
        return [dict(row) for row in chats.mappings()]

    @classmethod
    async def list_for_account(
        cls, session: AsyncSession, account: Account
    ) -> list["Conversation"]:
        return list(
            await session.scalars(
                select(cls)
                .where(
                    cls.is_visible_to(account),
                    cls.is_active,
                    cls.in_current_scope(),
                    cls.kind != ConversationKind.PREVIEW,
                    sqlalchemy.or_(cls.kind != ConversationKind.WORKFLOW, cls.is_written_in()),
                )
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
                .where(cls.connection_id == connection_id, cls.is_active)
                .order_by(cls.created_at.desc(), cls.id.desc())
            )
        )

    async def get_message(self, session: AsyncSession, message_id: str) -> Message | None:
        """One of the person's messages that this conversation shows."""
        return await session.scalar(
            select(Message).where(
                Message.id == message_id,
                Message.conversation_id.in_(self.select_shown_ids(self.id)),
                Message.role == MessageRole.USER,
            )
        )

    async def get_newest_message_id(self, session: AsyncSession) -> str:
        """The id of the newest message. The person answers a card once, so a card's
        buttons show only while its reply is the newest message."""
        return await session.scalar(
            select(Message.id)
            .where(Message.conversation_id == self.id)
            # created_at holds whole seconds, so the id orders messages of the same second.
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )

    async def get_review_until(self, session: AsyncSession) -> str | None:
        """The id of the newest written message, when the person replied to the agent after
        the last review. An answer to a question about a lesson is no reply. None while
        the newest reply asks the person something: the review's question would take the
        answer."""
        columns = (
            Message.conversation_id,
            Message.role,
            Message.body,
            Message.question,
            Message.unconfirmed_starts,
            Message.created_at,
        )
        newest = await self.get_newest_written_message(session, *columns)
        if newest and not newest.asks:
            reviewed_messages, new_messages = await self.list_messages_for_review(
                session, newest, *columns
            )
            is_answered = any(
                message.role == MessageRole.ASSISTANT for message in reviewed_messages
            )
            for message in new_messages:
                if (
                    message.role == MessageRole.USER
                    and is_answered
                    and not message.answers_lesson_question(
                        await message.list_asked_lessons(session, self.account_id)
                    )
                ):
                    return newest.id
                is_answered = is_answered or message.role == MessageRole.ASSISTANT

    async def get_newest_written_message(
        self, session: AsyncSession, *columns: QueryableAttribute
    ) -> Message | None:
        """The newest message that the person or the agent wrote. A note that Druks wrote
        for the agent stays out. Given ``columns``, only those load."""
        newest = (
            select(Message)
            .where(Message.conversation_id == self.id, ~Message.is_internal)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )
        if columns:
            newest = newest.options(load_only(*columns))
        return await session.scalar(newest)

    async def list_messages_for_review(
        self, session: AsyncSession, until: Message, *columns: QueryableAttribute
    ) -> tuple[list[Message], list[Message]]:
        """What the person and the agent wrote up to ``until``, oldest first: the last
        messages that the last review read, then the newest messages after them."""
        written = select(Message).where(
            Message.conversation_id == self.id,
            ~Message.is_internal,
            tuple_(Message.created_at, Message.id) <= (until.created_at, until.id),
        )
        if columns:
            written = written.options(load_only(*columns))
        newest_first = (Message.created_at.desc(), Message.id.desc())
        earlier_messages = []
        if self.reviewed_message_id:
            reviewed = await session.get(Message, self.reviewed_message_id)
            position = (reviewed.created_at, reviewed.id)
            earlier_messages = await session.scalars(
                written.where(tuple_(Message.created_at, Message.id) <= position)
                .order_by(*newest_first)
                .limit(LESSON_REVIEW_EARLIER_MESSAGES)
            )
            written = written.where(tuple_(Message.created_at, Message.id) > position)
        new_messages = await session.scalars(
            written.order_by(*newest_first).limit(LESSON_REVIEW_NEW_MESSAGES)
        )
        return list(earlier_messages)[::-1], list(new_messages)[::-1]

    @staticmethod
    async def get_outside_read(session: AsyncSession, messages: Sequence[Message]) -> dict | None:
        """The first tool call in ``messages`` that read outside content: a tool of an MCP
        server other than Druks' own, the Druks browser, a group's thread, or a web tool of
        the harness."""
        servers = [
            name for name in await McpServer.list_merged(session) if name != DRUKS_SERVER_NAME
        ]
        for message in messages:
            is_read = message.role == MessageRole.ASSISTANT and message.harness
            if is_read and (outside_read := message.get_outside_read(servers)):
                return outside_read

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

    async def interrupt_turn(
        self,
        session: AsyncSession,
        turn: Message,
        bridge_reply: tuple[str, list[dict]] | None = None,
    ) -> list[Message]:
        """End the running turn as interrupted, save what the agent wrote before it stopped as
        its reply, and return the messages of the turn. ``turn`` is the newest of them. Without
        ``bridge_reply``, the text and the tool calls come from the live events. A channel does
        not get this reply, as with a cancelled turn."""
        text, tool_calls = bridge_reply or await turn.get_live_text_and_tool_calls()
        await Conversation.get_locked(session, self.id)
        messages = await self.end_turn(session, MessageState.INTERRUPTED)
        # A deleted conversation takes no message.
        if messages and self.is_active and (text or tool_calls):
            await self.create_message(
                session,
                text,
                role=MessageRole.ASSISTANT,
                reply_to=turn,
                tool_calls=tool_calls,
                harness=turn.harness,
            )
        return messages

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
            previous_file = await session.get(FileRecord, self.session_file.id)
            previous_file.deleted_at = Base.utc_now()
        self.session_file = file


shown_conversations = Conversation.__table__.alias("shown_conversations")
# As an array, the ids find the messages by index. With IN, Postgres can read every message
# again for each chat of a list.
_is_shown = Message.conversation_id == sqlalchemy.any_(
    func.array(
        Conversation.select_shown_ids(Conversation.id).correlate(Conversation).scalar_subquery()
    )
)
Conversation.cost_usd = column_property(
    select(func.coalesce(func.sum(Message.cost_usd), 0.0))
    .where(_is_shown)
    .correlate_except(Message)
    .scalar_subquery(),
    deferred=True,
)
Conversation.message_count = column_property(
    select(func.count(Message.id)).where(_is_shown).correlate_except(Message).scalar_subquery()
)
Conversation.last_message_at = column_property(
    func.coalesce(
        select(func.max(Message.created_at))
        .where(_is_shown)
        .correlate_except(Message)
        .scalar_subquery(),
        Conversation.created_at,
    )
)
# A delivered message is the one the agent is answering now.
Conversation.active_message_id = column_property(
    select(Message.id)
    .where(_is_shown, Message.state == MessageState.DELIVERED)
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
    conversation: Mapped[Conversation] = relationship(lazy="joined")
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
        if delay_seconds:
            send_at = Base.utc_now() + timedelta(seconds=delay_seconds)
        elif send_at and not send_at.tzinfo:
            # The agent writes the time that the person said, which is local.
            send_at = send_at.replace(tzinfo=ZoneInfo(account.local_timezone))
        reminder = cls(conversation_id=conversation.id, account=account, body=body)
        reminder.change(send_at=send_at, cron=cron)
        session.add(reminder)
        return reminder

    def change(self, *, send_at: datetime | None, cron: str) -> None:
        """Send the reminder once at ``send_at``, or again and again on ``cron``."""
        if bool(send_at) == bool(cron):
            raise ReminderError("Give exactly one of send_at and cron.")
        if cron and not croniter.is_valid(cron):
            raise ReminderError(f"'{cron}' is not a cron. Write five fields, such as '0 9 * * 1'.")
        if send_at and send_at <= Base.utc_now():
            raise ReminderError("That time is past. Give a later one.")
        self.cron = cron
        try:
            self.next_send_at = self.get_next_send_at(Base.utc_now()) if cron else send_at
        except CroniterBadDateError as error:
            raise ReminderError(
                f"'{cron}' never comes due. Write a date that exists, such as '0 9 28 2 *'."
            ) from error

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
                    cls.conversation.has(Conversation.is_active),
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
                    cls.conversation.has(
                        sqlalchemy.and_(Conversation.is_active, Conversation.in_current_scope())
                    ),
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
                cls.conversation.has(
                    sqlalchemy.and_(Conversation.is_active, Conversation.in_current_scope())
                ),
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
