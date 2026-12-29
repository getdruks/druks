import secrets
from contextlib import suppress

from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.models import Account
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.services import Service, ServiceConnectError, auth
from druks.services.exceptions import ServiceNotConnectedError

from . import exceptions
from .client import TwilioClient


class Twilio(Service):
    """The Twilio account that provides the phone numbers. Each linked number has its own
    connection."""

    description = "Answers calls on your Twilio phone numbers."
    docs = "https://docs.druks.ai/services/twilio"
    required = False

    class Settings(BaseModel):
        account_sid: str = Field(title="Account SID")

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        client = TwilioClient(settings.account_sid, settings.api_key.get_secret_value())
        try:
            await client.get_account()
        except exceptions.TwilioError as error:
            raise ServiceConnectError(
                "Twilio did not accept this account SID and auth token. Paste them from the "
                "Twilio Console."
            ) from error
        return {}

    @classmethod
    async def get_client(cls, session: AsyncSession) -> TwilioClient:
        if row := await VaultSecret.lookup(session, cls.secret_kind, Audience.service(cls.slug)):
            return TwilioClient(row.identity["account_sid"], row.secrets["api_key"])
        raise ServiceNotConnectedError(cls.slug)

    @classmethod
    async def link(
        cls,
        session: AsyncSession,
        owner: Account,
        *,
        sid: str,
        calls_url: str,
        app: str | None = None,
    ) -> VaultSecret:
        """Save the number with a new signing secret, then point its calls at ``calls_url``.
        If Twilio refuses the URL, the caller's rollback removes the row."""
        client = await cls.get_client(session)
        number = await client.get_number(sid)
        identity = {"number": number["phone_number"], "sid": sid}
        if app:
            identity["app"] = app
        # A new row for each link, so a removed number keeps its calls.
        connection = VaultSecret(
            kind=SecretKind.SESSION,
            audience=Audience.service(cls.slug),
            account_id=owner.id,
            identity=identity,
            secrets={"signing_secret": secrets.token_urlsafe(32)},
        )
        session.add(connection)
        await session.flush()
        await client.set_voice_url(sid=sid, url=calls_url)
        return connection

    @classmethod
    async def unlink(cls, session: AsyncSession, connection: VaultSecret, reason: str) -> None:
        """Clear the number's voice URL, so its calls stop. The row stays, with its calls."""
        client = await cls.get_client(session)
        # The account may have released the number. Then there is no URL to clear.
        with suppress(exceptions.TwilioNotFoundError):
            await client.set_voice_url(sid=connection.identity["sid"], url="")
        await connection.revoke(reason)

    @classmethod
    async def disconnect(cls, session: AsyncSession) -> None:
        """Unlink every number first. Clearing a voice URL needs the account's auth token."""
        # Agent imports Twilio to link its phone number.
        from druks.agents.models import AgentChannel  # noqa: PLC0415

        for connection in await session.scalars(
            select(VaultSecret).where(
                VaultSecret.kind == SecretKind.SESSION,
                VaultSecret.audience == Audience.service(cls.slug),
                VaultSecret.revoked_at.is_(None),
            )
        ):
            await cls.unlink(session, connection, "service_disconnected")
            if "app" not in connection.identity:
                await session.execute(
                    delete(AgentChannel).where(AgentChannel.connection_id == connection.id)
                )
        await super().disconnect(session)

    @classmethod
    async def list_connections(cls, session: AsyncSession, app: str) -> list[VaultSecret]:
        """An app's numbers, removed ones included."""
        return list(
            await session.scalars(
                select(VaultSecret)
                .where(
                    VaultSecret.kind == SecretKind.SESSION,
                    VaultSecret.audience == Audience.service(cls.slug),
                    VaultSecret.identity["app"].astext == app,
                )
                .order_by(VaultSecret.created_at, VaultSecret.id)
            )
        )

    @classmethod
    async def get_for_number(cls, session: AsyncSession, number: str) -> VaultSecret | None:
        return await session.scalar(
            select(VaultSecret).where(
                VaultSecret.kind == SecretKind.SESSION,
                VaultSecret.audience == Audience.service(cls.slug),
                VaultSecret.revoked_at.is_(None),
                VaultSecret.identity["number"].astext == number,
            )
        )

    @classmethod
    async def get_connection(cls, session: AsyncSession, connection_id: str) -> VaultSecret | None:
        """A number's connection, live or removed."""
        connection = await session.get(VaultSecret, connection_id)
        if (
            connection
            and connection.kind == SecretKind.SESSION
            and connection.audience == Audience.service(cls.slug)
        ):
            return connection
        return

    @classmethod
    async def list_linked_sids(cls, session: AsyncSession) -> set[str]:
        return set(
            await session.scalars(
                select(VaultSecret.identity["sid"].astext).where(
                    VaultSecret.kind == SecretKind.SESSION,
                    VaultSecret.audience == Audience.service(cls.slug),
                    VaultSecret.revoked_at.is_(None),
                )
            )
        )

    @classmethod
    async def list_unlinked_numbers(cls, session: AsyncSession) -> list[dict]:
        """The account's numbers that take calls and are not linked yet."""
        linked_sids = await cls.list_linked_sids(session)
        client = await cls.get_client(session)
        return [
            number for number in await client.list_numbers() if number["sid"] not in linked_sids
        ]
