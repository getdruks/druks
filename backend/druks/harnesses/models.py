from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from druks.accounts.models import Account
from druks.models import Base
from druks.secrets.models import VaultSecret

from .constants import API_KEY


class ProviderCatalog(Base):
    """The models a provider offers, ``{"id", "label"}`` each with ids
    namespaced ``provider/model``; ``label`` names the provider. A provider has one
    shared list, read over the installation's key, and one list for each type of login
    there, which every account with such a login uses."""

    __tablename__ = "provider_catalogs"

    provider: Mapped[str] = mapped_column(primary_key=True)
    # What ``Provider.get_credential_type`` gives for the credential that reads the list.
    credential_type: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    models: Mapped[Any] = mapped_column(JSONB)
    # What Models.dev lists as each model's cost, in dollars per million tokens. The key is
    # the model's ID without the provider.
    prices: Mapped[dict[str, dict]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    fetched_at: Mapped[datetime] = mapped_column(default=Base.utc_now, onupdate=Base.utc_now)

    @property
    def billing(self) -> str:
        return "api_key" if self.credential_type == API_KEY else "subscription"

    @classmethod
    async def list_all(cls, session: AsyncSession, account: Account) -> list["ProviderCatalog"]:
        """The lists that ``account`` sees: the shared ones and those of its logins. A provider
        with neither gives the list of the unattended account's login, because a public agent
        runs on that login when the provider has no key."""
        shared = await session.scalars(select(cls).where(cls.credential_type == API_KEY))
        catalogs = [*shared, *await cls._list_for_logins(session, account)]
        providers = {catalog.provider for catalog in catalogs}
        unattended = await cls._list_for_logins(session, await Account.get_default(session))
        catalogs += [catalog for catalog in unattended if catalog.provider not in providers]
        return sorted(catalogs, key=lambda catalog: catalog.provider)

    @classmethod
    async def _list_for_logins(
        cls, session: AsyncSession, account: Account
    ) -> list["ProviderCatalog"]:
        # Cycle: the providers load this model.
        from .providers import get_provider  # noqa: PLC0415

        catalogs = []
        for login in await VaultSecret.list_subscriptions(session, account_id=account.id):
            credential_type = get_provider(login.audience_name).get_credential_type(login)
            if catalog := await cls.lookup(session, login.audience_name, credential_type):
                catalogs.append(catalog)
        return catalogs

    @classmethod
    async def lookup(
        cls, session: AsyncSession, provider: str, credential_type: str = API_KEY
    ) -> "ProviderCatalog | None":
        """The provider's list for a type of login, or its shared list."""
        return await session.get(cls, (provider, credential_type))

    @classmethod
    async def get_prices(cls, session: AsyncSession, provider: str) -> dict[str, dict]:
        """What the provider's models cost. Models.dev gives one price for each model, so
        the newest list of the provider that has prices holds them."""
        prices = await session.scalar(
            select(cls.prices)
            .where(cls.provider == provider, cls.prices != {})
            .order_by(cls.fetched_at.desc())
            .limit(1)
        )
        return prices or {}

    @classmethod
    async def create(
        cls,
        session: AsyncSession,
        provider: str,
        models: list[dict],
        *,
        label: str,
        credential_type: str = API_KEY,
    ) -> "ProviderCatalog":
        """Store the provider's list for a type of login, or its shared list."""
        row = await cls.lookup(session, provider, credential_type)
        if not row:
            row = cls(provider=provider, credential_type=credential_type)
            session.add(row)
        row.models = models
        row.label = label
        row.fetched_at = Base.utc_now()
        await session.flush()
        return row

    async def delete(self) -> None:
        await self.session.delete(self)
        await self.session.flush()
