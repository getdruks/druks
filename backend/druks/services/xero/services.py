import logging

import httpx
from pydantic import BaseModel, Field

from druks.services import OauthExchangeError, Service, auth

from .client import XeroClient
from .exceptions import XeroError

logger = logging.getLogger(__name__)


class Xero(Service):
    """The installation's Xero organisation, as each person who signs in through the Xero app of
    the installation. A sign-in acts as its Xero user, with the scopes that the apps of the
    installation ask for."""

    description = (
        "An app of yours at Xero that people sign in through. In the Xero developer portal, open "
        "My Apps, and create a web app. Give it the redirect URI: the address of this dashboard, "
        "then /api/oauth/callback. Paste the name of the Xero organisation that Druks acts in, as "
        "Xero shows it, and the client ID and a client secret of the app here. Each person then "
        "signs in to Xero in Settings, and allows access to that organisation. Druks reads its "
        "contacts and invoices, creates and changes contacts, and creates draft sales invoices, "
        "as that person. It does not approve, send or pay an invoice."
    )
    host = "api.xero.com"
    required = False

    class Settings(BaseModel):
        organisation: str = Field(
            title="Organisation",
            description="The name of the organisation in Xero, such as Demo Company (Global).",
        )

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://login.xero.com/identity/connect/authorize",
            token_endpoint="https://identity.xero.com/connect/token",
            identity_endpoint="https://identity.xero.com/connect/userinfo",
            # offline_access gives the refresh token, and the userinfo needs the other three.
            identity_scopes=("offline_access", "openid", "profile", "email"),
            identity_key="sub",
            # Since March 2, 2026, a new app gets only Xero's granular scopes, such as
            # accounting.invoices in place of accounting.transactions.
            access={
                "read": ("accounting.contacts.read", "accounting.invoices.read"),
                "write": ("accounting.contacts", "accounting.invoices"),
            },
        )

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            """The Xero user of the sign-in, from Xero's userinfo, and the ID of the organisation
            that the card names, from ``GET /connections``. A sign-in reaches each organisation
            that its user allowed for the app, so Druks takes it only when exactly one of them
            has the name of the card."""
            user = await super().get_identity(access_token)
            if not (user.get("sub") and user.get("email")):
                raise OauthExchangeError(
                    cls.service.slug, "Druks read no user from the userinfo of Xero", context={}
                )
            row = await cls.service.get()
            try:
                tenants = await XeroClient(access_token).list_tenants()
            except XeroError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            except httpx.HTTPError as error:
                # The message of a transport error can quote a header, and so the access token.
                logger.warning("Druks could not reach Xero: %s", type(error).__name__)
                raise OauthExchangeError(
                    cls.service.slug, "Druks could not reach Xero", context={}
                ) from error
            organisation = row.identity["organisation"]
            tenant_ids = [
                tenant["tenantId"] for tenant in tenants if tenant["tenantName"] == organisation
            ]
            if len(tenant_ids) != 1:
                names = ", ".join(tenant["tenantName"] for tenant in tenants)
                raise OauthExchangeError(
                    cls.service.slug,
                    f"The sign-in must reach one organisation named {organisation!r}. It "
                    f"reaches: {names}. Allow {organisation!r} at Xero, or put one of these "
                    "names on the card",
                    context={},
                )
            return {"sub": user["sub"], "email": user["email"], "tenant_id": tenant_ids[0]}

    @classmethod
    async def get_client(cls, connection) -> XeroClient:
        """The Xero calls of the sign-in ``connection``, as its Xero user, in the organisation
        that the card names."""
        token = await connection.get_access_token()
        return XeroClient(token, connection.row.identity["tenant_id"])
