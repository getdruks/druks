import logging
from typing import ClassVar

from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.chat.enums import ConversationKind
from druks.chat.exceptions import ChannelHasNoThreadsError, ChannelStartsNoConversationsError
from druks.chat.models import Conversation, Message
from druks.notifications.models import Notification
from druks.registry import channel_registry
from druks.services import Service
from druks.services.exceptions import ServiceNotConnectedError

logger = logging.getLogger(__name__)


class Channel:
    """A way people reach a Bot. It is live while its service is connected. Its name
    is the source of the conversations that arrive through it."""

    name: ClassVar[str]
    service: ClassVar[type[Service]]
    # Whether chat runs agent turns on the channel's conversations. False when something
    # outside chat answers the people on the channel.
    has_turns: ClassVar[bool] = True
    # Whether the person confirms each workflow that the agent starts.
    workflows_need_confirmation: ClassVar[bool] = True
    # Whether chat_read_thread reads the channel's threads, where other people write too.
    has_readable_threads: ClassVar[bool] = False
    # Whether the channel shows a parked run's controls and the agent's choices as buttons.
    has_buttons: ClassVar[bool] = False
    # Whether the channel shows the agent's form and a parked run's questions and note as
    # inputs. Only without them does a click on a control that needs more reach the agent.
    has_inputs: ClassVar[bool] = False
    # Whether the channel draws the blocks that the agent shows.
    has_blocks: ClassVar[bool] = False
    # Whether the channel posts the notifications of an account that have no conversation.
    has_account_notifications: ClassVar[bool] = False
    # Whether the channel shows a run's status in one message, which it edits as the run moves.
    has_editable_status: ClassVar[bool] = False
    # Whether the channel sends messages at the top of a room, in a conversation there.
    has_room_messaging: ClassVar[bool] = False
    # The reaction that acknowledges a person's message, as the channel names it.
    reaction_ack: ClassVar[str]

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        channel_registry.register(cls)

    @classmethod
    def shows_question(cls, ask: dict) -> bool:
        """Whether the channel shows the question's fields as inputs, or its choices as
        buttons."""
        return cls.has_inputs if ask["fields"] else cls.has_buttons

    @classmethod
    async def get_prompt_context(cls, session: AsyncSession, conversation: Conversation) -> dict:
        """Facts about where the conversation lives, for the Bot's prompt."""
        return {}

    @classmethod
    async def list_conversation_rooms(cls, conversations: list[Conversation]) -> dict[str, str]:
        """Room names by conversation id. Direct conversations have no room."""
        return {}

    @staticmethod
    async def list_room_names(conversations: list[Conversation]) -> dict[str, str]:
        """The room names available at this read, grouped by channel."""
        names = {}
        for channel in channel_registry.all():
            found_conversations = [
                conversation
                for conversation in conversations
                if conversation.source == channel.name
            ]
            if channel.has_room_messaging:
                names.update(
                    {
                        conversation.id: conversation.title
                        for conversation in found_conversations
                        if conversation.kind == ConversationKind.SCHEDULE
                    }
                )
                found_conversations = [
                    conversation
                    for conversation in found_conversations
                    if conversation.kind != ConversationKind.SCHEDULE
                ]
            if found_conversations:
                try:
                    names.update(await channel.list_conversation_rooms(found_conversations))
                except ServiceNotConnectedError:
                    pass
                except Exception:
                    logger.warning("Could not read room names for %s", channel.name, exc_info=True)
        return names

    @classmethod
    async def send_reply(
        cls, session: AsyncSession, conversation: Conversation, reply: Message
    ) -> None:
        """Send the agent's reply to where the conversation lives."""
        raise NotImplementedError

    @classmethod
    async def start_workflow_thread(
        cls, session: AsyncSession, conversation: Conversation, message: Message
    ) -> None:
        """Post ``message`` where the account of the web conversation gets its
        notifications, and move the conversation to the thread under it. The person
        needs no tag there. A person that the channel cannot reach keeps the web
        conversation."""
        raise NotImplementedError

    @classmethod
    def validate_fields(cls, fields: list[dict]) -> None:
        """Refuse the fields of the agent's form that the channel cannot show, with a
        FormError that says why. A channel takes every form unless it says otherwise."""

    @classmethod
    async def post_buttons(
        cls,
        session: AsyncSession,
        conversation: Conversation | None,
        notification: Notification,
    ) -> str | None:
        """Post the notification where the conversation lives, with its fields as inputs and
        its actions as buttons. Fields without actions get a Submit button. A notification
        that an answer closed before the post says that its question is closed instead.
        Without a conversation, post the notification where its account reads the channel.
        Returns the posted message's id, as the channel names it, or None when the account
        reads the channel nowhere."""
        raise NotImplementedError

    @classmethod
    async def remove_buttons(
        cls,
        session: AsyncSession,
        conversation: Conversation | None,
        notification: Notification,
    ) -> None:
        """Take the buttons off the notification's posted message, and say that its
        question is closed."""
        raise NotImplementedError

    @classmethod
    async def update_question(
        cls,
        session: AsyncSession,
        conversation: Conversation | None,
        notification: Notification,
    ) -> None:
        """Show the notification's posted message as the notification is now, with its
        inputs and its buttons."""
        raise NotImplementedError

    @classmethod
    async def show_status(
        cls,
        session: AsyncSession,
        conversation: Conversation | None,
        notification: Notification,
        body: str,
        blocks: list[dict],
    ) -> str | None:
        """Show ``body`` and ``blocks``, a run's status as its message draws it, where the
        conversation lives: post the message, or edit the message that the status's
        ``message_id`` names. Without a conversation, post it where the status's account
        reads the channel. Returns the message's id, as the channel names it, or None when
        the account reads the channel nowhere."""
        raise NotImplementedError

    @classmethod
    async def acknowledge(
        cls, session: AsyncSession, conversation: Conversation, message: Message
    ) -> None:
        """Show the person that the agent has their message."""
        raise NotImplementedError

    @classmethod
    async def show_working(
        cls, session: AsyncSession, conversation: Conversation, message: Message, is_working: bool
    ) -> None:
        """Show the person that the agent works on the turn of ``message``, or stop showing it.
        A channel with no such sign shows nothing."""

    @classmethod
    async def read_thread(cls, session: AsyncSession, conversation: Conversation) -> list[dict]:
        """The conversation's thread at its source, oldest first."""
        raise ChannelHasNoThreadsError(f"A {cls.name} conversation has no thread to read.")

    @classmethod
    async def download_file(
        cls, session: AsyncSession, conversation: Conversation, file_id: str
    ) -> tuple[bytes, str, str]:
        """A file on the conversation's thread, by the id its source gave it, as its
        bytes, name, and content type."""
        raise ChannelHasNoThreadsError(f"A {cls.name} conversation has no thread files to read.")

    @classmethod
    async def start_conversation(
        cls, session: AsyncSession, conversation: Conversation, *, phone: str, name: str
    ) -> Conversation:
        """A direct chat with a person on the conversation's connection, under the
        conversation's account. Nothing is sent."""
        raise ChannelStartsNoConversationsError(
            f"A {cls.name} conversation cannot start a chat with a person."
        )

    @classmethod
    async def list_rooms(
        cls, *, account: Account | None = None, members_only: bool = False
    ) -> list[dict]:
        """The id and name of each room that the bot joined. With ``account``, only the rooms
        that the account can see. With ``members_only``, only the rooms that it joined too."""
        raise NotImplementedError

    @classmethod
    async def create_room_conversation(
        cls, session: AsyncSession, *, account_id: str, agent_id: str | None, room: str
    ) -> Conversation:
        """The internal conversation at the top of a room on the channel, under the account
        and with the agent. Each reply there is a new message in the room."""
        raise NotImplementedError
