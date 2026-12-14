import json
import secrets

from dbos import DBOS
from microsoft_teams.api import Account as TeamsAccount
from microsoft_teams.api import CreateConversationParams, MessageActivityInput
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.chat.channels.base import Channel
from druks.chat.enums import ConversationSource
from druks.chat.models import Conversation, Message
from druks.chat.service import deliver
from druks.prompts import render_prompt
from druks.redis import get_client
from druks.registry import iter_apps
from druks.secrets.models import VaultSecret
from druks.services.microsoft_teams import MicrosoftTeams
from druks.settings import get_settings

from . import constants


class MsteamsChannel(Channel):
    """The Druks bot in Microsoft Teams. A person writes to it in a personal chat."""

    name = ConversationSource.MSTEAMS
    service = MicrosoftTeams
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
        """Save a personal chat message in the linked account's conversation with the Bot,
        start its turn, and return the conversation. The message of a person who is not
        linked waits under a private link until they connect their Microsoft account."""
        account = await cls.lookup_account(session, row, activity)
        if not account:
            await cls.send_link(activity)
            return
        person = activity["from"]
        conversation = await Conversation.get_or_create_for_user(
            session,
            row,
            account_id=account.id,
            source=ConversationSource.MSTEAMS,
            user_id=person["id"],
            user_name=person.get("name", ""),
            user_phone="",
            thread_id="",
        )
        await conversation.create_message(
            session,
            activity["text"],
            source_id=f"{activity['conversation']['id']}:{activity['id']}",
        )
        await session.commit()
        await DBOS.start_workflow_async(deliver, conversation.id)
        return conversation

    @classmethod
    async def post(cls, chat_id: str, text: str) -> str:
        """Post ``text`` in the chat ``chat_id``, and return the source ID of the message."""
        client = await MicrosoftTeams.get_bot_client()
        posted = await client.conversations.create_activity(
            chat_id, MessageActivityInput(text=text, text_format="extendedmarkdown")
        )
        return f"{chat_id}:{posted.id}"

    @classmethod
    async def get_welcome(cls) -> str:
        """What the bot says when it meets a person, for this installation's apps and
        address."""
        return await render_prompt(
            constants.WELCOME_TEMPLATE,
            apps=[app for app in iter_apps() if app.description and not app.builtin],
            endpoint=get_settings().urls.endpoint.rstrip("/"),
        )

    @classmethod
    async def send_link(cls, activity: dict) -> None:
        """Hold the message under a private link, and send the person the link in their
        personal chat, after the welcome if they have not had it."""
        token = secrets.token_urlsafe(32)
        await get_client().set(
            name=constants.LINK_KEY.format(token=token),
            value=json.dumps(activity),
            ex=constants.LINK_TTL_SECONDS,
        )
        chat_id = activity["conversation"]["id"]
        is_first_contact = await get_client().set(
            name=constants.WELCOME_KEY.format(user=activity["from"]["id"]),
            value="1",
            nx=True,
            ex=constants.WELCOME_TTL_SECONDS,
        )
        if is_first_contact:
            await cls.post(chat_id, await cls.get_welcome())
        endpoint = get_settings().urls.endpoint.rstrip("/")
        await cls.post(
            chat_id,
            constants.LINK_MESSAGE.format(url=f"{endpoint}/api/chat/services/msteams/link/{token}"),
        )

    @classmethod
    async def send_reply(
        cls, session: AsyncSession, conversation: Conversation, reply: Message
    ) -> None:
        """Post the reply in the person's chat, in pieces that fit a Teams message. The
        first piece's Teams ID is the reply's source ID. Teams gives the chat that the bot
        and the person already have."""
        card = await MicrosoftTeams.get()
        client = await MicrosoftTeams.get_bot_client()
        chat = await client.conversations.create(
            CreateConversationParams(
                members=[TeamsAccount(id=conversation.user_id)],
                tenant_id=card.identity["tenant_id"],
            )
        )
        source_ids = [
            await cls.post(chat.id, reply.answer[start : start + constants.MESSAGE_TEXT_LIMIT])
            for start in range(0, len(reply.answer), constants.MESSAGE_TEXT_LIMIT)
        ]
        reply.source_id = source_ids[0]
        await session.commit()

    @classmethod
    async def acknowledge(
        cls, session: AsyncSession, conversation: Conversation, message: Message
    ) -> None:
        """React to the person's message."""
        chat_id, _, activity_id = message.source_id.rpartition(":")
        client = await MicrosoftTeams.get_bot_client()
        await client.conversations.add_reaction(chat_id, activity_id, cls.reaction_ack)
