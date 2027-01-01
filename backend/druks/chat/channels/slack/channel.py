import json
import logging
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from functools import partial

import aiohttp
from dbos import DBOS
from slack_sdk.errors import SlackApiError
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.chat.channels.base import Channel
from druks.chat.enums import ConversationKind, ConversationSource
from druks.chat.exceptions import ChannelHasNoThreadsError, FileNotInThreadError, FormError
from druks.chat.models import Automation, Conversation, Message
from druks.chat.service import deliver
from druks.exceptions import ValidationError
from druks.files.datastructures import File
from druks.locks import lock
from druks.notifications.constants import CLOSED_MESSAGE, STATUS_REASON
from druks.notifications.exceptions import ChannelUnavailableError, DeliveryError
from druks.notifications.models import Notification, mint_correlation_token
from druks.prompts import render_prompt
from druks.redis import get_client
from druks.registry import iter_apps
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.slack import Slack
from druks.services.slack.client import SLACK_CUSTOMIZE_SCOPE, SlackClient
from druks.settings import get_settings

from .constants import (
    LINK_KEY,
    LINK_MESSAGE,
    LINK_TTL_SECONDS,
    MARKDOWN_TEXT_LIMIT,
    MESSAGE_BLOCKS_LIMIT,
    SEND_LOCK,
    THREAD_MESSAGES,
    UNACCEPTED_AUTOMATION_REPLY,
    UNLINKED_REPLY,
    WELCOME_KEY,
    WELCOME_TEMPLATE,
    WELCOME_TTL_SECONDS,
    WORKING_STATUS,
)
from .delivery import check_input, get_blocks
from .delivery import deliver as deliver_notification

logger = logging.getLogger(__name__)


def get_thread_id(message: dict) -> str:
    """Where a message lives, as the room and the thread in one id. A direct message
    has none. A message at the top of a room starts a thread at itself."""
    if message["channel_type"] == "im":
        return ""
    return f"{message['channel']}:{message.get('thread_ts') or message['ts']}"


class SlackChannel(Channel):
    name = ConversationSource.SLACK
    service = Slack
    has_readable_threads = True
    has_buttons = True
    has_inputs = True
    has_blocks = True
    has_account_notifications = True
    has_editable_status = True
    has_room_messaging = True
    reaction_ack = "eyes"

    @classmethod
    async def get_user_id(cls, session: AsyncSession, account_id: str) -> str | None:
        """The Slack user of the account, from its sign-in to Slack."""
        sign_ins = await VaultSecret.list_account_connections(
            session, audience=Audience.service(Slack.slug), account_id=account_id
        )
        if sign_ins:
            return sign_ins[0].identity["subject"]

    @classmethod
    async def list_rooms(
        cls, *, account: Account | None = None, members_only: bool = False
    ) -> list[dict]:
        """The rooms the bot joined, sorted by name. With ``account``, only the rooms that
        the account can see: each public one, and each private one that the account's
        Slack user is in too. With members_only, both must have joined each room."""
        client = await Slack.get_client()
        rooms = sorted(await client.list_member_channels(), key=lambda room: room["name"])
        if account:
            shared_ids = set()
            if user_id := await cls.get_user_id(account.session, account.id):
                user_rooms = await client.list_member_channels(user=user_id)
                shared_ids = {room["id"] for room in user_rooms}
            rooms = [
                room
                for room in rooms
                if room["id"] in shared_ids or (not members_only and not room["is_private"])
            ]
        return rooms

    @classmethod
    async def list_channel_names(cls) -> dict[str, str]:
        """Display names by channel id, kept in Redis for five minutes per Slack team."""
        connection = await Slack.get()
        key = f"slack:team:{connection.identity['team_id']}:channel_names"
        if names := await get_client().get(key):
            return json.loads(names)
        names = {room["id"]: room["name"] for room in await cls.list_rooms()}
        await get_client().set(key, json.dumps(names), ex=5 * 60)
        return names

    @classmethod
    async def list_conversation_rooms(cls, conversations: list[Conversation]) -> dict[str, str]:
        rooms = {}
        if any(conversation.thread_id for conversation in conversations):
            rooms = await cls.list_channel_names()
        return {
            conversation.id: f"#{rooms[room_id]}"
            for conversation in conversations
            if (room_id := conversation.thread_id.partition(":")[0]) in rooms
        }

    @classmethod
    async def lookup_account(
        cls, session: AsyncSession, row: VaultSecret, message: dict
    ) -> Account | None:
        """The account with a live Slack grant for the Slack user who wrote the message."""
        authority = Slack.Authentication.get_authority(row.identity["team_id"])
        owner_id = await VaultSecret.get_owner_id(
            session, authority=authority, subject=message["user"]
        )
        return await session.get(Account, owner_id) if owner_id else None

    @classmethod
    async def route_message(
        cls, session: AsyncSession, row: VaultSecret, message: dict
    ) -> Conversation | None:
        """Route a message for the bot, and return the conversation that takes it. A
        direct message or a tag reaches the linked account's own conversation, or waits
        under a private link until the person connects their Slack account. A tag
        followed by an agent's name reaches the person's conversation with that agent. A
        tag that names none reaches the agent that owns the thread, or else the
        channel's agent, or else the Bot. So does a reply in a direct message thread
        that Druks started for a workflow, or a reply from a person whose tag is off in
        a room thread. Each other reply in a direct message is a direct message.

        The tag of an automation, which is another app's bot or a workflow, reaches the
        default account once an admin accepted the automation, and the agent as a
        person's tag does. Its first tag waits for that. Everything else is not for the
        bot."""
        thread_id = get_thread_id(message)
        mention = f"<@{row.identity['bot_user_id']}>"
        is_tagged = mention in message["text"]
        is_addressed = not thread_id or is_tagged
        if bot_id := message.get("bot_id"):
            automation = await Automation.get_or_none(
                session, connection_id=row.id, source_id=bot_id
            )
            if not automation:
                await cls.hold_message(session, row, message=message)
                return
            if not automation.is_accepted:
                return
            account = await Account.get_default(session)
        else:
            if not is_addressed and await Conversation.is_tag_required_for_user(
                session, row, user_id=message["user"], thread_id=thread_id
            ):
                # Most of a room's traffic: a message that names nobody.
                logger.info(
                    "The bot ignores a message in Slack channel %s: untagged person.",
                    message["channel"],
                )
                return
            account = await cls.lookup_account(session, row, message)
            if not account:
                if is_addressed:
                    await cls.send_link(message)
                return
        if not thread_id and message.get("thread_ts"):
            # A reply in a thread of a direct message is for the direct conversation,
            # which has the history. Only a thread that Druks started for a workflow is
            # a conversation of its own.
            workflow_conversation = await Conversation.get_for_thread(
                session,
                row,
                account_id=account.id,
                thread_id=f"{message['channel']}:{message['thread_ts']}",
            )
            if workflow_conversation:
                thread_id = workflow_conversation.thread_id
        agent = None
        if is_tagged:
            # "@Druks, Security engineer" and "@Druks: Security engineer" name it too.
            text = message["text"].partition(mention)[2].lstrip(",: \n")
            agent = await Agent.lookup(session, text)
        if not agent and thread_id:
            agent = await Conversation.get_thread_owner(
                session, row, thread_id=thread_id
            ) or await Agent.get_for_room(session, message["channel"])
        if agent and not agent.is_visible_to(account):
            # A reply with no tag gets no refusal, because it can be for a person in the
            # thread.
            if is_addressed:
                room, _, thread_ts = thread_id.partition(":")
                owner = await session.get(Account, agent.owner_id)
                client = SlackClient(token=await Slack.get_bot_token())
                await client.post_markdown(
                    room or message["user"],
                    PRIVATE_AGENT_MESSAGE.format(owner=owner.username),
                    thread_ts=thread_ts,
                )
            return
        return await cls.save_message(
            session,
            row,
            account=account,
            message=message,
            thread_id=thread_id,
            agent_id=agent.id if agent else None,
        )

    @classmethod
    async def save_message(
        cls,
        session: AsyncSession,
        row: VaultSecret,
        account: Account,
        message: dict,
        *,
        thread_id: str,
        agent_id: str | None,
    ) -> Conversation:
        """Save the message in the account's conversation with the agent, or with the
        Bot, in the thread ``thread_id``, and start its turn. Each file that the message
        carries is a Druks file: the first on the message, each further one on a message
        of its own. A message with no text and no file gives the agent nothing to read."""
        client = SlackClient(token=await Slack.get_bot_token())
        shares = message.get("files", [])
        # Every download first: a failed one then leaves no file on disk.
        contents = [await client.download(share["url_private_download"]) for share in shares]
        files = [
            await File.create(
                name=share["name"],
                content_type=share["mimetype"],
                content=content,
                app="chat",
                uploaded_by=account.id,
            )
            for share, content in zip(shares, contents, strict=True)
        ]
        conversation = await Conversation.get_or_create_for_user(
            session,
            row,
            account_id=account.id,
            source=ConversationSource.SLACK,
            # A workflow's post has no user. Its bot ID stands for the person.
            user_id=message.get("user") or message["bot_id"],
            user_name="",
            user_phone="",
            thread_id=thread_id,
            agent_id=agent_id,
        )
        # Else the agent takes the bot's own mention for the person that it answers.
        text = message["text"].replace(f"<@{row.identity['bot_user_id']}>", "").strip()
        source_id = f"{message['channel']}:{message['ts']}"
        if files:
            await conversation.create_message(session, text, source_id=source_id, file=files[0])
            for share, file in zip(shares[1:], files[1:], strict=True):
                await conversation.create_message(
                    session, body="", source_id=f"{source_id}:{share['id']}", file=file
                )
        elif text:
            await conversation.create_message(session, text, source_id=source_id)
        else:
            return conversation
        await session.commit()
        await DBOS.start_workflow_async(deliver, conversation.id)
        return conversation

    @classmethod
    async def get_prompt_context(cls, session: AsyncSession, conversation: Conversation) -> dict:
        """Whether the conversation is the top of a room, whether other people write in
        its thread, whether the person must tag the bot there, and whom a question there
        mentions. The agent's prompt reads them. A thread in a direct message has only its
        person."""
        room, _, thread_ts = conversation.thread_id.partition(":")
        return {
            "is_room": bool(room and not thread_ts),
            "mention": cls.get_mention(conversation),
            # The id of a direct message starts with D.
            "is_shared_thread": bool(room and not room.startswith("D")),
            "is_tag_required": await Conversation.is_tag_required_for_user(
                session,
                conversation.connection,
                user_id=conversation.user_id,
                thread_id=conversation.thread_id,
            ),
        }

    @classmethod
    async def get_welcome(cls) -> str:
        """What the bot says when it meets a room or a person, for this installation's
        apps and address."""
        return await render_prompt(
            WELCOME_TEMPLATE,
            apps=[app for app in iter_apps() if app.description and not app.builtin],
            endpoint=get_settings().urls.endpoint.rstrip("/"),
        )

    @classmethod
    async def send_link(cls, message: dict) -> None:
        """Hold the message under a private link, and send the person the link in their
        DM, after the welcome if they have not had it. In a room, also tell them in the
        thread where the link is."""
        token = secrets.token_urlsafe(32)
        await get_client().set(
            name=LINK_KEY.format(token=token), value=json.dumps(message), ex=LINK_TTL_SECONDS
        )
        endpoint = get_settings().urls.endpoint.rstrip("/")
        client = SlackClient(token=await Slack.get_bot_token())
        is_first_contact = await get_client().set(
            name=WELCOME_KEY.format(user=message["user"]),
            value="1",
            nx=True,
            ex=WELCOME_TTL_SECONDS,
        )
        if is_first_contact:
            await client.post_markdown(message["user"], await cls.get_welcome())
        # Slack drops a message that only one person sees unless they are active in
        # that client. The link goes to their DM, which keeps it.
        await client.post_markdown(
            message["user"],
            LINK_MESSAGE.format(url=f"{endpoint}/api/chat/services/slack/link/{token}"),
        )
        if thread_id := get_thread_id(message):
            room, _, thread_ts = thread_id.partition(":")
            await client.post_markdown(
                room, UNLINKED_REPLY.format(user=message["user"]), thread_ts=thread_ts
            )

    @classmethod
    async def hold_message(cls, session: AsyncSession, row: VaultSecret, message: dict) -> None:
        """Keep the first tag of an automation until an admin accepts the automation,
        and tell the thread where an admin does that."""
        client = SlackClient(token=await Slack.get_bot_token())
        bot = (await client.bots_info(bot=message["bot_id"]))["bot"]
        session.add(
            Automation(
                connection_id=row.id, source_id=bot["id"], name=bot["name"], first_message=message
            )
        )
        # The flush comes before the post: a second first tag of one automation fails here
        # and posts nothing.
        await session.flush()
        endpoint = get_settings().urls.endpoint.rstrip("/")
        room, _, thread_ts = get_thread_id(message).partition(":")
        await client.post_markdown(
            room,
            UNACCEPTED_AUTOMATION_REPLY.format(url=f"{endpoint}/apps/chat/settings/channels"),
            thread_ts=thread_ts,
        )

    @classmethod
    def get_mention(cls, conversation: Conversation) -> str | None:
        """The Slack user that a question mentions: the person of a run that reports in the
        thread of a room. Slack tells a person of a reply in a channel only when it
        mentions them, or when they wrote in the thread."""
        if conversation.room_conversation_id and ":" in conversation.thread_id:
            return conversation.user_id

    @classmethod
    @asynccontextmanager
    async def hold_thread(
        cls, session: AsyncSession, conversation: Conversation
    ) -> AsyncIterator[None]:
        """Send one message of the conversation at a time. The first message of a run in a
        room starts the thread of the run, and the next send reads the thread. Commit the
        new thread before the block ends."""
        async with lock(SEND_LOCK.format(conversation=conversation.id)):
            await session.refresh(conversation, ["thread_id"])
            yield

    @classmethod
    async def send_reply(
        cls, session: AsyncSession, conversation: Conversation, reply: Message
    ) -> None:
        """Post the reply where the conversation lives, in pieces that fit a markdown
        block. The first piece's Slack id is the reply's source id. A reply that shows blocks
        goes out as one message, as a notice does: its text, then its blocks as Slack draws
        them. An agent's reply shows the agent's name and picture."""
        client = SlackClient(token=await Slack.get_bot_token())
        sender = await cls.get_sender(conversation)
        async with cls.hold_thread(session, conversation):
            room, _, thread_ts = conversation.thread_id.partition(":")
            if reply.blocks:
                blocks = reply.answer_blocks
                posted = await deliver_notification(
                    client,
                    room or conversation.user_id,
                    ui.Stack(blocks).to_markdown(),
                    session=session,
                    account=conversation.account,
                    blocks=blocks,
                    thread_ts=thread_ts,
                    **sender,
                )
                reply.source_id = f"{posted['channel']}:{posted['ts']}"
                conversation.start_thread(reply.source_id)
            else:
                async for piece in reply.iter_unsent_pieces(MARKDOWN_TEXT_LIMIT):
                    posted = await client.post_markdown(
                        room or conversation.user_id, piece, thread_ts=thread_ts, **sender
                    )
                    # A send that runs again skips this piece, so its id is saved now.
                    if not reply.source_id:
                        reply.source_id = f"{posted['channel']}:{posted['ts']}"
                        conversation.start_thread(reply.source_id)
                        room, _, thread_ts = conversation.thread_id.partition(":")
                        await session.commit()
            await session.commit()

    @classmethod
    async def get_sender(cls, conversation: Conversation) -> dict:
        """The name and picture of the agent of the conversation, for a new message. Without
        an agent or the customize scope, Slack shows the app's name and picture."""
        if conversation.agent and SLACK_CUSTOMIZE_SCOPE in (await Slack.get_grant()).scopes:
            return {"username": conversation.agent.name, "icon_url": conversation.agent.picture_url}
        return {}

    @classmethod
    async def start_workflow_thread(
        cls, session: AsyncSession, conversation: Conversation, message: Message
    ) -> None:
        account = conversation.account
        user_id = await cls.get_user_id(session, account.id)
        # Without a sign-in, Druks cannot tell which Slack user answers in the thread.
        if not user_id:
            return
        post = partial(
            deliver_notification,
            await Slack.get_client(),
            body=message.body,
            session=session,
            account=account,
            **await cls.get_sender(conversation),
        )
        rooms = [room for room in (account.notification_channel_id, user_id) if room]
        try:
            message.source_id = await cls._post_to_rooms(rooms, post)
        except DeliveryError as error:
            # A post that Slack refuses does not stop the workflow. The web chat has the
            # message.
            logger.warning("Slack has no thread for conversation %s: %s", conversation.id, error)
            return
        conversation.source = ConversationSource.SLACK
        conversation.connection_id = (await Slack.get()).id
        conversation.user_id = user_id
        # The id of the first message is the id of its thread.
        conversation.thread_id = message.source_id
        conversation.is_tag_required = False

    @classmethod
    async def create_room_conversation(
        cls, session: AsyncSession, *, account_id: str, agent_id: str | None, room: str
    ) -> Conversation:
        """The internal conversation at the top of the Slack channel that ``room`` names by
        id or by name. The bot and the person must both be members: Druks posts in a
        channel for nobody who is not in it."""
        user_id = await cls.get_user_id(session, account_id)
        if not user_id:
            raise ValidationError(
                "Druks does not know the person's Slack account. Ask them to connect Slack "
                "in Druks first."
            )
        client = SlackClient(token=await Slack.get_bot_token())
        # A person writes #eng. Slack sends a mention as <#C0123ABCD|eng>.
        name = room.strip("<>").removeprefix("#").partition("|")[0]
        bot_rooms = [
            bot_room
            for bot_room in await client.list_member_channels()
            if name in (bot_room["id"], bot_room["name"])
        ]
        if not bot_rooms:
            raise ValidationError(f"The bot is not in {room}. Invite it to the channel first.")
        found_room = bot_rooms[0]
        shared_rooms = await client.list_member_channels(user=user_id)
        if found_room["id"] not in [shared_room["id"] for shared_room in shared_rooms]:
            raise ValidationError(
                f"The person is not in #{found_room['name']}. Ask them to join the channel "
                "first, or choose a channel that they are in."
            )
        room_conversation = await Conversation.get_or_create_for_user(
            session,
            await Slack.get(),
            account_id,
            source=ConversationSource.SLACK,
            user_id=user_id,
            user_name="",
            user_phone="",
            thread_id=found_room["id"],
            agent_id=agent_id,
        )
        room_conversation.title = f"#{found_room['name']}"
        room_conversation.kind = ConversationKind.SCHEDULE
        return room_conversation

    @classmethod
    def validate_fields(cls, fields: list[dict]) -> None:
        """Refuse fields whose message Slack refuses: more blocks than one message holds, or
        a name, a text, or options past their Slack limits. The check reads the blocks that
        delivery posts. A field's name is the id of its block."""
        blocks = get_blocks(text="", fields=fields, token=mint_correlation_token())
        if len(blocks) > MESSAGE_BLOCKS_LIMIT:
            raise FormError(
                f"A Slack message holds {MESSAGE_BLOCKS_LIMIT} blocks: the question, an input "
                f"for each field, and the Submit button. Ask {MESSAGE_BLOCKS_LIMIT - 2} fields "
                "or fewer."
            )
        # The inputs come between the question and the Submit button.
        for block in blocks[1:-1]:
            check_input(block)

    @classmethod
    async def post_buttons(
        cls,
        session: AsyncSession,
        conversation: Conversation | None,
        notification: Notification,
    ) -> str | None:
        """Post the notification in the conversation's thread, or its DM. A notification
        that an answer closed before the post says that its question is closed, in place
        of its buttons and inputs. Without a conversation, post the notification for its
        account in the channel that the person chose. When the bot cannot post there, post
        it in the bot's DM with their Slack user. An account with neither gets no
        message.

        The question of a run goes in the thread of the run's status. When Slack refuses the
        reply, the question goes where each other notification goes."""
        return await cls._post(
            session,
            conversation=conversation,
            notification=notification,
            body=notification.body,
            blocks=notification.blocks,
        )

    @classmethod
    async def _post(
        cls,
        session: AsyncSession,
        conversation: Conversation | None,
        notification: Notification,
        body: str,
        blocks: list[dict] | None,
    ) -> str | None:
        """Post ``body`` and ``blocks`` as the message of the notification, where
        ``post_buttons`` says. A status gives its content as its message draws it."""
        thread_ts, sender, mention = "", {}, None
        fields, actions = await notification.get_inputs(session)
        outcome = ""
        account = await notification.get_account(session)
        async with cls.hold_thread(session, conversation) if conversation else nullcontext():
            if conversation:
                room, _, thread_ts = conversation.thread_id.partition(":")
                user_id = conversation.user_id
                rooms = [room or user_id]
                sender = await cls.get_sender(conversation)
                if notification.is_acknowledged:
                    actions, fields, outcome = None, None, CLOSED_MESSAGE
                elif notification.reason != STATUS_REASON:
                    mention = cls.get_mention(conversation)
            else:
                user_id = await cls.get_user_id(session, account.id)
                rooms = [room for room in (account.notification_channel_id, user_id) if room]
                if not rooms:
                    return
            post = partial(
                deliver_notification,
                SlackClient(token=await Slack.get_bot_token()),
                body=body,
                session=session,
                account=account,
                blocks=blocks,
                thread_ts=thread_ts,
                mention=mention,
                actions=actions,
                fields=fields,
                token=notification.correlation_token,
                deep_link=notification.deep_link,
                outcome=outcome,
                question_offset=notification.question_offset,
                **sender,
            )
            status = await notification.get_posted_status(session)
            # A chat in a thread has the status in that thread already.
            if status and user_id and not thread_ts:
                room, status_ts = status.message_id.split(":")
                try:
                    # In a channel, Slack tells a person of a reply only when it mentions them.
                    posted = await post(room, thread_ts=status_ts, mention=user_id)
                except DeliveryError as error:
                    logger.warning("question %s left its thread: %s", notification.id, error)
                else:
                    return f"{posted['channel']}:{posted['ts']}"
            message_id = await cls._post_to_rooms(rooms, post)
            if conversation:
                conversation.start_thread(message_id)
                await session.commit()
            return message_id

    @staticmethod
    async def _post_to_rooms(rooms: list[str], post: Callable) -> str:
        """Post in the first of ``rooms`` that takes the message, and give the Slack id
        of the message."""
        try:
            posted = await post(rooms[0])
        except ChannelUnavailableError:
            # The next room takes a notification that the first one refuses.
            if not rooms[1:]:
                raise
            posted = await post(rooms[1])
        return f"{posted['channel']}:{posted['ts']}"

    @classmethod
    async def remove_buttons(
        cls,
        session: AsyncSession,
        conversation: Conversation | None,
        notification: Notification,
    ) -> None:
        """Edit the notification's message to say that its question is closed."""
        room, message_ts = notification.message_id.split(":")
        await deliver_notification(
            SlackClient(token=await Slack.get_bot_token()),
            channel=room,
            body=notification.body,
            session=session,
            account=await notification.get_account(session),
            blocks=notification.blocks,
            message_ts=message_ts,
            deep_link=notification.deep_link,
            outcome=CLOSED_MESSAGE,
            question_offset=notification.question_offset,
        )

    @classmethod
    async def show_status(
        cls,
        session: AsyncSession,
        conversation: Conversation | None,
        notification: Notification,
        body: str,
        blocks: list[dict],
    ) -> str | None:
        """Edit the status's message in the channel that Slack gave it, such as a DM, to show
        ``body`` and ``blocks``. A status with no message yet posts where ``post_buttons``
        posts."""
        if notification.message_id:
            room, message_ts = notification.message_id.split(":")
            await deliver_notification(
                SlackClient(token=await Slack.get_bot_token()),
                channel=room,
                body=body,
                session=session,
                account=await notification.get_account(session),
                blocks=blocks,
                message_ts=message_ts,
                deep_link=notification.deep_link,
            )
            return notification.message_id
        return await cls._post(
            session, conversation=conversation, notification=notification, body=body, blocks=blocks
        )

    @classmethod
    async def acknowledge(
        cls, session: AsyncSession, conversation: Conversation, message: Message
    ) -> None:
        """React to the person's message."""
        client = SlackClient(token=await Slack.get_bot_token())
        room, ts = message.source_id.split(":")[:2]
        try:
            await client.reactions_add(channel=room, timestamp=ts, name=cls.reaction_ack)
        except SlackApiError as error:
            if error.response["error"] == "already_reacted":
                logger.info("Slack message %s already has the reaction", message.source_id)
                return
            raise

    @classmethod
    async def show_working(
        cls, session: AsyncSession, conversation: Conversation, message: Message, is_working: bool
    ) -> None:
        """Set Slack's status line while the agent works, or clear it. The line goes under the
        conversation's thread. Outside a thread, the line goes under the person's message
        that the turn answers. A turn that a click starts answers the person's last message
        before it. A reply clears the line in a thread but not in a DM, so the end of each
        turn clears it. A failed call or a disconnected Slack only logs: the line never stops
        a turn."""
        room, _, thread_ts = conversation.thread_id.partition(":")
        if not thread_ts:
            source_id = await conversation.get_answered_source_id(session, message)
            if not source_id:
                return
            room, thread_ts = source_id.split(":")[:2]
        try:
            client = SlackClient(token=await Slack.get_bot_token())
            await client.assistant_threads_setStatus(
                channel_id=room,
                thread_ts=thread_ts,
                status=WORKING_STATUS if is_working else "",
                **await cls.get_sender(conversation),
            )
        except (
            ServiceNotConnectedError,
            SlackApiError,
            aiohttp.ClientError,
            TimeoutError,
        ) as error:
            logger.warning("Slack could not show the status of message %s: %s", message.id, error)

    @classmethod
    def get_block_text(cls, block: dict) -> str:
        """A link shows its URL, so that the agent can follow it."""
        match block["type"]:
            case "plain_text" | "mrkdwn" | "text":
                return block["text"]
            case "link":
                if block.get("text"):
                    return f"{block['text']} ({block['url']})"
                return block["url"]
            case "user":
                return f"<@{block['user_id']}>"
            case "channel":
                return f"<#{block['channel_id']}>"
            case "emoji":
                return f":{block['name']}:"
            case "header":
                return cls.get_block_text(block["text"])
            case "section":
                pieces = [block.get("text"), *block.get("fields", [])]
                return "\n".join(cls.get_block_text(piece) for piece in pieces if piece)
            case "context":
                return " ".join(cls.get_block_text(element) for element in block["elements"])
            case "rich_text" | "rich_text_list":
                return "\n".join(cls.get_block_text(element) for element in block["elements"])
            case "rich_text_section" | "rich_text_preformatted" | "rich_text_quote":
                return "".join(cls.get_block_text(element) for element in block["elements"])
        return ""

    @classmethod
    def get_message_text(cls, message: dict, *, bot_user_id: str) -> str:
        """Rich text counts only when the text is empty, because a person's message
        repeats its text as a rich text block. Druks puts its whole message in the text.
        Its blocks repeat it."""
        text = message["text"]
        if message.get("user") == bot_user_id:
            return text
        pieces = [text]
        for attachment in message.get("attachments", []):
            title = attachment.get("title", "")
            if attachment.get("title_link"):
                title = f"{title} ({attachment['title_link']})"
            pieces += [attachment.get("pretext", ""), title, attachment.get("text", "")]
            pieces += [
                ": ".join(part for part in (field.get("title"), field.get("value")) if part)
                for field in attachment.get("fields", [])
            ]
            pieces += [cls.get_block_text(block) for block in attachment.get("blocks", [])]
            pieces.append(attachment.get("footer", ""))
        pieces += [
            cls.get_block_text(block)
            for block in message.get("blocks", [])
            if not text or block["type"] != "rich_text"
        ]
        return "\n".join(piece for piece in pieces if piece)

    @classmethod
    async def read_thread(cls, session: AsyncSession, conversation: Conversation) -> list[dict]:
        """The thread's newest messages, oldest first, with who wrote each one and the
        files on it. A reply is this conversation's by its recorded Slack id, because
        every agent in the thread posts as the one bot. A workflow's or another app's post
        has no user, so its bot stands for the author. Its name is the post's username,
        which Slack sends only when the post sets one, else the bot's name."""
        room, _, thread_ts = conversation.thread_id.partition(":")
        if not thread_ts:
            raise ChannelHasNoThreadsError(
                "A direct message outside a thread or the top of a room has no thread to read."
            )
        client = SlackClient(token=await Slack.get_bot_token())
        messages = await client.list_replies(
            channel=room, thread_ts=thread_ts, limit=THREAD_MESSAGES
        )
        own_replies = await conversation.list_reply_source_ids(session)
        bot_user_id = (await Slack.get()).identity["bot_user_id"]
        return [
            {
                "ts": message["ts"],
                "user_id": message.get("user") or message["bot_id"],
                "user_name": await client.get_user_name(message["user"])
                if "user" in message
                else message.get("username") or await client.get_bot_name(message["bot_id"]),
                "text": cls.get_message_text(message, bot_user_id=bot_user_id),
                "files": [
                    {
                        "id": shared["id"],
                        "name": shared["name"],
                        "content_type": shared["mimetype"],
                    }
                    for shared in message.get("files", [])
                ],
                "is_from_you": f"{room}:{message['ts']}" in own_replies,
                "is_from_user": (message.get("user") or message["bot_id"]) == conversation.user_id,
            }
            for message in messages
        ]

    @classmethod
    async def download_file(
        cls, session: AsyncSession, conversation: Conversation, file_id: str
    ) -> tuple[bytes, str, str]:
        """A file shared in the room where the conversation's thread lives, by its
        Slack id, as its bytes, name, and content type."""
        room, _, _ = conversation.thread_id.partition(":")
        if not room:
            raise ChannelHasNoThreadsError(
                "A direct message outside a thread has no thread to read."
            )
        client = SlackClient(token=await Slack.get_bot_token())
        shared_file = (await client.files_info(file=file_id))["file"]
        if room not in shared_file["channels"] + shared_file["groups"] + shared_file["ims"]:
            raise FileNotInThreadError(
                f"File {file_id} is not shared where this thread lives. "
                "Give the id of a file that the thread lists."
            )
        content = await client.download(shared_file["url_private_download"])
        return content, shared_file["name"], shared_file["mimetype"]
