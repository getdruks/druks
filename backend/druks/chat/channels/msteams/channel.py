import contextlib
import json
import logging
import mimetypes
import secrets
from html.parser import HTMLParser

from dbos import DBOS
from microsoft_teams import cards
from microsoft_teams.api import MessageActivityInput
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.chat.channels.base import Channel
from druks.chat.constants import QUESTION_LIMIT
from druks.chat.enums import ConversationSource
from druks.chat.exceptions import ChannelHasNoThreadsError, FormError
from druks.chat.models import Conversation, Message
from druks.chat.service import deliver
from druks.files.datastructures import File
from druks.notifications.constants import CLOSED_MESSAGE
from druks.notifications.models import Notification, mint_correlation_token
from druks.prompts import render_prompt
from druks.redis import get_client
from druks.registry import iter_apps
from druks.secrets.models import VaultSecret
from druks.services.microsoft import MicrosoftError
from druks.services.microsoft_teams import MicrosoftTeams
from druks.services.microsoft_teams.client import MicrosoftTeamsClient
from druks.services.microsoft_teams.webhooks import list_files
from druks.settings import get_settings

from . import constants, delivery

logger = logging.getLogger(__name__)


def get_thread_id(activity: dict) -> str:
    """Where a message lives, as the team and the thread's conversation in one key. Teams
    names a thread by a conversation, and a reply posts to it. A personal chat has none."""
    if activity["conversation"]["conversationType"] == "personal":
        return ""
    return f"{activity['channelData']['team']['id']}/{activity['conversation']['id']}"


def get_tag(activity: dict) -> str:
    """The text of the bot's tag in the message, such as ``<at>Druks</at>``. Empty when the
    message does not tag the bot."""
    for entity in activity.get("entities", []):
        if entity["type"] == "mention" and entity["mentioned"]["id"] == activity["recipient"]["id"]:
            return entity["text"]
    return ""


class MessageText(HTMLParser):
    """The text of the HTML that Graph gives for a Teams message. A tag of a person shows
    as @ and their name, and a link shows its address, so that the agent can follow it."""

    def __init__(self) -> None:
        super().__init__()
        self.text = ""
        self.address = ""

    def handle_starttag(self, tag, attrs):
        if tag == "at":
            self.text += "@"
        if tag == "br":
            self.text += "\n"
        if tag == "a":
            self.address = dict(attrs).get("href", "")

    def handle_endtag(self, tag):
        if tag in ("p", "div"):
            self.text += "\n"
        # A pasted address is already the text of its link.
        if tag == "a" and not self.text.endswith(self.address):
            self.text += f" ({self.address})"

    def handle_data(self, data):
        self.text += data


def list_card_words(element: dict) -> list[str]:
    """The words of an element of an Adaptive Card and of the elements inside it. The agent
    reads the words of a chart in its fallback."""
    if element.get("type", "").startswith("Chart.") and "fallback" in element:
        return list_card_words(element["fallback"])
    words = []
    for key in ("text", "title", "label", "altText", "codeSnippet"):
        if element.get(key):
            words.append(element[key])
    for fact in element.get("facts", []):
        words.append(f"{fact['title']}: {fact['value']}")
    for key in ("body", "items", "columns", "rows", "cells", "actions", "choices"):
        for child in element.get(key, []):
            words.extend(list_card_words(child))
    if "card" in element:
        words.extend(list_card_words(element["card"]))
    return words


class MsteamsChannel(Channel):
    """The Druks bot in Microsoft Teams. A person writes to it in a personal chat, or tags it
    in a thread of a team channel."""

    name = ConversationSource.MSTEAMS
    service = MicrosoftTeams
    has_readable_threads = True
    has_buttons = True
    has_inputs = True
    has_blocks = True
    reaction_ack = "1f440_eyes"

    @classmethod
    async def lookup_account(
        cls, session: AsyncSession, row: VaultSecret, activity: dict
    ) -> Account | None:
        """The account with a live sign-in on the card for the Microsoft user who wrote the
        message."""
        authority = MicrosoftTeams.Authentication.get_authority(row.identity["tenant_id"])
        owner_id = await VaultSecret.get_owner_id(
            session, authority=authority, subject=activity["from"]["aadObjectId"]
        )
        return await session.get(Account, owner_id) if owner_id else None

    @classmethod
    async def route_message(
        cls, session: AsyncSession, row: VaultSecret, activity: dict
    ) -> Conversation | None:
        """Route a message for the bot as ``SlackChannel.route_message`` does, and return
        the conversation that takes it. No agent belongs to a Teams channel, so a tag that
        names no agent reaches the agent that owns the thread, or else the Bot."""
        thread_id = get_thread_id(activity)
        tag = get_tag(activity)
        is_addressed = not thread_id or bool(tag)
        person = activity["from"]
        if not is_addressed and await Conversation.is_tag_required_for_user(
            session, row, user_id=person["id"], thread_id=thread_id
        ):
            # Most of a team channel's traffic: a message that names nobody.
            return
        account = await cls.lookup_account(session, row, activity)
        if not account:
            if is_addressed:
                await cls.send_link(activity)
            return
        agent = None
        if tag:
            # "@Druks, Security engineer" and "@Druks: Security engineer" name it too.
            agent = await Agent.lookup(session, activity["text"].partition(tag)[2].lstrip(",: \n"))
        if not agent and thread_id:
            agent = await Conversation.get_thread_owner(session, row, thread_id=thread_id)
        if agent and not agent.is_visible_to(account):
            # A reply with no tag gets no refusal, because it can be for a person in the
            # thread.
            if is_addressed:
                await delivery.post(activity["conversation"]["id"], PRIVATE_AGENT_MESSAGE)
            return
        return await cls.save_message(
            session, row, account, activity, agent_id=agent.id if agent else None
        )

    @classmethod
    async def save_message(
        cls,
        session: AsyncSession,
        row: VaultSecret,
        account: Account,
        activity: dict,
        *,
        agent_id: str | None,
    ) -> Conversation | None:
        """Save the message in the account's conversation with the agent, or with the Bot,
        for its place, and start its turn. Each file that the message carries is a Druks
        file: the first on the message, each further one on a message of its own. A file
        that Teams does not give saves nothing, and the bot tells the person. A tag with
        nothing else gives the agent nothing to read."""
        shares = list_files(activity)
        # Every download first: a failed one then leaves no file on disk.
        contents = []
        for shared in shares:
            try:
                contents.append(await MicrosoftTeams.download_file(shared))
            except MicrosoftError as error:
                logger.warning("Chat could not save Teams message %s: %s", activity["id"], error)
                await delivery.post(
                    activity["conversation"]["id"],
                    constants.FILE_NOT_DOWNLOADED.format(name=shared["name"]),
                )
                return
        files = [
            await File.create(
                name=shared["name"],
                content_type=mimetypes.guess_type(shared["name"])[0] or "application/octet-stream",
                content=content,
                app="chat",
                uploaded_by=account.id,
            )
            for shared, content in zip(shares, contents, strict=True)
        ]
        person = activity["from"]
        conversation = await Conversation.get_or_create_for_user(
            session,
            row,
            account_id=account.id,
            source=ConversationSource.MSTEAMS,
            user_id=person["id"],
            user_name=person.get("name", ""),
            user_phone="",
            thread_id=get_thread_id(activity),
            agent_id=agent_id,
        )
        # Else the agent takes the bot's own tag for the person that it answers. A message
        # with only a file may come with no text.
        text = activity.get("text", "").replace(get_tag(activity), "").strip()
        source_id = f"{activity['conversation']['id']}:{activity['id']}"
        if files:
            await conversation.create_message(session, text, source_id=source_id, file=files[0])
            # A Teams chat ID holds ":", so acknowledge reads the Teams message before ";".
            for place, file in enumerate(files[1:], start=1):
                await conversation.create_message(
                    session, body="", source_id=f"{source_id};file={place}", file=file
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
        """Whether the person must tag the bot in the conversation's thread. The agent's
        prompt reads it."""
        return {
            "is_tag_required": await Conversation.is_tag_required_for_user(
                session,
                conversation.connection,
                user_id=conversation.user_id,
                thread_id=conversation.thread_id,
            ),
        }

    @classmethod
    async def get_chat_id(cls, conversation: Conversation) -> str:
        """The Teams chat where the conversation lives: its thread, or else the bot's personal
        chat with the person."""
        _, _, chat_id = conversation.thread_id.partition("/")
        return chat_id or await delivery.get_personal_chat(conversation.user_id)

    @classmethod
    def validate_fields(cls, fields: list[dict]) -> None:
        """Refuse fields that Teams has no input for, or whose message is too large with the
        longest question that the agent can ask."""
        form = delivery.get_question("x" * QUESTION_LIMIT, fields, [], mint_correlation_token())
        message = MessageActivityInput().add_card(cards.AdaptiveCard(body=form))
        if delivery.get_message_size(message) > constants.MESSAGE_BYTES_LIMIT:
            raise FormError("The form is too large for Teams. Ask for fewer fields or options.")

    @classmethod
    async def post_buttons(
        cls, session: AsyncSession, conversation: Conversation, notification: Notification
    ) -> str:
        chat_id = await cls.get_chat_id(conversation)
        return await delivery.deliver_notification(session, notification, chat_id)

    @classmethod
    async def remove_buttons(
        cls, session: AsyncSession, conversation: Conversation, notification: Notification
    ) -> None:
        chat_id, _, activity_id = notification.message_id.rpartition(":")
        await delivery.deliver_notification(
            session, notification, chat_id, activity_id=activity_id, outcome=CLOSED_MESSAGE
        )

    @classmethod
    async def update_question(
        cls, session: AsyncSession, conversation: Conversation, notification: Notification
    ) -> None:
        chat_id, _, activity_id = notification.message_id.rpartition(":")
        await delivery.deliver_notification(session, notification, chat_id, activity_id=activity_id)

    @classmethod
    async def get_welcome(cls) -> str:
        """What the bot says when it meets a team or a person, for this installation's apps
        and address."""
        return await render_prompt(
            constants.WELCOME_TEMPLATE,
            apps=[app for app in iter_apps() if app.description and not app.builtin],
            endpoint=get_settings().urls.endpoint.rstrip("/"),
        )

    @classmethod
    async def send_link(cls, activity: dict) -> None:
        """Hold the message under a private link, and send the person the link in their
        personal chat, after the welcome if they have not had it. In a team channel, first
        tell them in the thread where the link is."""
        token = secrets.token_urlsafe(32)
        await get_client().set(
            name=constants.LINK_KEY.format(token=token),
            value=json.dumps(activity),
            ex=constants.LINK_TTL_SECONDS,
        )
        person = activity["from"]
        chat_id = activity["conversation"]["id"]
        if get_thread_id(activity):
            await delivery.post(chat_id, constants.UNLINKED_REPLY)
            chat_id = await delivery.get_personal_chat(person["id"])
        is_first_contact = await get_client().set(
            name=constants.WELCOME_KEY.format(user=person["id"]),
            value="1",
            nx=True,
            ex=constants.WELCOME_TTL_SECONDS,
        )
        if is_first_contact:
            await delivery.post(chat_id, await cls.get_welcome())
        endpoint = get_settings().urls.endpoint.rstrip("/")
        await delivery.post(
            chat_id,
            constants.LINK_MESSAGE.format(url=f"{endpoint}/api/chat/services/msteams/link/{token}"),
        )

    @classmethod
    async def send_reply(
        cls, session: AsyncSession, conversation: Conversation, reply: Message
    ) -> None:
        """Post the reply where the conversation lives: one card when it has blocks, or else
        its text in pieces that fit a Teams message. The first piece's Teams ID is the
        reply's source ID."""
        chat_id = await cls.get_chat_id(conversation)
        if reply.blocks:
            stack = ui.Stack(reply.answer_blocks)
            reply.source_id = await delivery.deliver(
                session,
                chat_id,
                stack.to_markdown(),
                account=conversation.account,
                blocks=stack.blocks,
                controls=[],
            )
        else:
            async for piece in reply.iter_unsent_pieces(constants.MESSAGE_TEXT_LIMIT):
                source_id = await delivery.post(chat_id, piece)
                # A send that runs again skips this piece, so its id is saved now.
                if not reply.source_id:
                    reply.source_id = source_id
                    await session.commit()
        await session.commit()

    @classmethod
    async def acknowledge(
        cls, session: AsyncSession, conversation: Conversation, message: Message
    ) -> None:
        """React to the person's message. Each file of one Teams message is a message of its
        own, and each reacts to that Teams message."""
        chat_id, _, activity_id = message.source_id.partition(";file=")[0].rpartition(":")
        client = await MicrosoftTeams.get_bot_client()
        await client.conversations.add_reaction(chat_id, activity_id, cls.reaction_ack)

    @classmethod
    def get_message_text(cls, message: dict) -> str:
        """The text of a Graph message. Teams writes a message as HTML, and Graph gives its
        Adaptive Cards as attachments."""
        content = message["body"]["content"]
        if message["body"]["contentType"] == "html":
            parser = MessageText()
            parser.feed(content)
            content = parser.text
        words = [content.strip()]
        for attachment in message.get("attachments", []):
            if attachment["contentType"] == constants.ADAPTIVE_CARD_CONTENT_TYPE:
                # Another bot's unreadable card must not hide the rest of the thread.
                with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):
                    card = json.loads(attachment["content"])
                    words.append("\n".join(list_card_words(card)))
        return "\n".join(filter(bool, words))

    @classmethod
    async def read_thread(cls, session: AsyncSession, conversation: Conversation) -> list[dict]:
        """The thread's first message and its newest replies, oldest first, with who wrote
        each one. A reply is this conversation's by its recorded Teams ID, because every
        agent in the thread posts as the one bot. Graph names a person by their Microsoft
        user ID, so a message is the person's when that ID is linked to the conversation's
        account."""
        team_id, _, chat_id = conversation.thread_id.partition("/")
        if not chat_id:
            raise ChannelHasNoThreadsError("A personal chat has no thread to read.")
        channel_id, _, root_id = chat_id.partition(";messageid=")
        # Graph names a team by its group, which not every message carries.
        bot = await MicrosoftTeams.get_bot_client()
        group_id = (await bot.teams.get_by_id(team_id)).aad_group_id
        graph = MicrosoftTeamsClient(
            MicrosoftTeams.host, await MicrosoftTeams.get_app_token("graph")
        )
        root = await graph.get_message(group_id, channel_id, root_id)
        replies = sorted(
            await graph.list_replies(group_id, channel_id, root_id),
            key=lambda reply: reply["createdDateTime"],
        )
        posts = [
            message
            for message in [root, *replies[-constants.THREAD_MESSAGES :]]
            if message["messageType"] == "message" and not message["deletedDateTime"]
        ]
        card = await MicrosoftTeams.get()
        authority = MicrosoftTeams.Authentication.get_authority(card.identity["tenant_id"])
        people = {post["from"]["user"]["id"] for post in posts if post["from"]["user"]}
        owners = {
            person: await VaultSecret.get_owner_id(session, authority=authority, subject=person)
            for person in people
        }
        own_replies = await conversation.list_reply_source_ids(session)
        return [
            {
                "ts": post["createdDateTime"],
                "user_id": author["id"],
                "user_name": author["displayName"],
                "text": cls.get_message_text(post),
                "files": [],
                "is_from_you": f"{chat_id}:{post['id']}" in own_replies,
                "is_from_user": owners.get(author["id"]) == conversation.account_id,
            }
            for post in posts
            if (author := post["from"]["user"] or post["from"]["application"])
        ]
