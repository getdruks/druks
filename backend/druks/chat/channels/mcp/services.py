from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from druks.accounts.enums import AccountKind
from druks.accounts.models import Account
from druks.catalog import Catalog
from druks.catalog.records import AppRecord
from druks.chat.enums import BotAccess
from druks.exceptions import ValidationError
from druks.harnesses.config import has_credential
from druks.harnesses.providers import provider_label
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.services import Service
from druks.settings import get_settings
from druks.user_settings.models import InstallationSettings, SettingsOverride


class Mcp(Service):
    """The MCP connections of the installation's public Bots. Mcp has nothing to set up, so no
    list of services shows it."""

    @classmethod
    async def get_for_app(cls, session: AsyncSession, app: str) -> VaultSecret | None:
        return await session.scalar(
            select(VaultSecret).where(
                VaultSecret.kind == SecretKind.SESSION,
                VaultSecret.audience == Audience.service(cls.slug),
                VaultSecret.identity["app"].astext == app,
                VaultSecret.revoked_at.is_(None),
            )
        )

    @classmethod
    async def get_connection(cls, session: AsyncSession, connection_id: str) -> VaultSecret | None:
        connection = await session.get(VaultSecret, connection_id)
        if (
            connection
            and connection.kind == SecretKind.SESSION
            and connection.audience == Audience.service(cls.slug)
        ):
            return connection

    @classmethod
    async def is_connected(cls) -> bool:
        """Whether the installation sets the sign-in endpoints of ``[manager]``. A person
        reaches MCP only through that sign-in service."""
        return bool(get_settings().manager.authorization_endpoint.strip())

    @classmethod
    async def link(cls, session: AsyncSession, app: AppRecord) -> VaultSecret:
        """The app's live MCP connection. When the app has none, Druks creates it with a new bot
        account."""
        if not await cls.is_connected():
            raise ValidationError(
                "MCP needs a sign-in service. Set the sign-in endpoints in [manager]."
            )
        catalog = await Catalog.current(session)
        bot = catalog.get_bot(app.name)
        if not bot or bot.access != BotAccess.PUBLIC:
            raise ValidationError(
                f"App {app.name!r} has no public Bot. Select an app with a public Bot."
            )
        if connection := await cls.get_for_app(session, app.name):
            return connection
        settings = await InstallationSettings.get_or_create(session)
        overrides = await SettingsOverride.list_by_key(session)

        for instruction in catalog.instructions_of(app.name):
            model = await SettingsOverride.agent_model(
                session, instruction.id, settings=settings, overrides=overrides
            )
            billing = await SettingsOverride.agent_billing(
                session, instruction.id, settings=settings, overrides=overrides
            )
            provider = await provider_label(session, model.value.partition("/")[0])
            if billing.value == "subscription":
                raise ValidationError(
                    f"Instruction {instruction.id!r} uses {provider} subscription billing. "
                    "Select API key billing before you turn on MCP."
                )
            if not await has_credential(session, model.value, "api_key"):
                raise ValidationError(
                    f"Instruction {instruction.id!r} needs an API key from {provider}. "
                    f"Add the {provider} key in Settings → Providers."
                )

        try:
            async with session.begin_nested():
                owner = await Account.create_for_bot(session, AccountKind.BOT)
                connection = VaultSecret(
                    kind=SecretKind.SESSION,
                    audience=Audience.service(cls.slug),
                    account_id=owner.id,
                    identity={"app": app.name},
                    secrets={},
                )
                session.add(connection)
                await session.flush()
        except IntegrityError as error:
            # Another turn-on linked the app first. The index keeps its connection, and this
            # turn-on answers with it.
            if error.orig.diag.constraint_name != "ix_vault_one_mcp_connection":
                raise
            if connection := await cls.get_for_app(session, app.name):
                return connection
            raise
        return connection
