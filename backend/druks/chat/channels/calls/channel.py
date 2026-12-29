from sqlalchemy import Row, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.chat.channels.base import Channel
from druks.chat.enums import ConversationSource
from druks.chat.models import Conversation, Message
from druks.secrets.models import VaultSecret
from druks.services.twilio import Twilio
from druks.settings import get_settings

from .exceptions import CallsLinkError
from .services import Voice


class CallsChannel(Channel):
    name = ConversationSource.CALL
    service = Voice
    has_turns = False

    @staticmethod
    async def link_number(
        session: AsyncSession, *, sid: str, app: str | None = None
    ) -> VaultSecret:
        webhook_base = get_settings().urls.webhook_base
        if not webhook_base:
            raise CallsLinkError(
                "Druks has no public address that Twilio can send calls to. "
                "Set urls.webhook_host or urls.endpoint."
            )
        if sid in await Twilio.list_linked_sids(session):
            raise CallsLinkError("This number is already linked. Remove it first.")
        owner = await Account.create_for_bot(session, AccountKind.BOT)
        calls_url = f"{webhook_base}/_external/twilio/calls/"
        return await Twilio.link(session, owner, app=app, sid=sid, calls_url=calls_url)

    @staticmethod
    async def unlink_number(session: AsyncSession, number_id: str) -> None:
        connection = await Twilio.get_connection(session, number_id)
        await Twilio.unlink(session, connection, "user")

    @classmethod
    async def list_calls(cls, session: AsyncSession, number_id: str) -> list[Row]:
        """A number's calls, newest first, each with the time of its last line."""
        # A run's outcome can arrive after the call ends, so only the lines count.
        is_line = (Message.conversation_id == Conversation.id) & ~Message.is_internal
        last_line_at = func.coalesce(func.max(Message.created_at), Conversation.created_at)
        calls = await session.execute(
            select(
                Conversation.id,
                Conversation.user_phone.label("caller"),
                Conversation.created_at,
                last_line_at.label("last_line_at"),
            )
            .outerjoin(Message, is_line)
            .where(Conversation.connection_id == number_id, Conversation.is_active)
            .group_by(Conversation.id)
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        )
        return calls.all()

    @classmethod
    async def list_lines(cls, session: AsyncSession, call_id: str) -> list[Row]:
        """A call's lines, in the order they were said."""
        # A caller line holds its words in the transcript, and an assistant line in the body.
        words = func.coalesce(func.nullif(Message.transcript, ""), Message.body)
        lines = await session.execute(
            select(Message.id, Message.role, words.label("text"))
            .where(Message.conversation_id == call_id, ~Message.is_internal)
            .order_by(Message.source_id)
        )
        return lines.all()
