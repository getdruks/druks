import logging
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field, field_validator

from druks.services import OauthExchangeError, Service, auth
from druks.services.oauth import fetch_identity

from .client import QuickbooksClient
from .exceptions import QuickbooksError

logger = logging.getLogger(__name__)

# The host of Intuit's userinfo for each host of the Accounting API, from Intuit's discovery
# documents for production and for sandbox companies.
USERINFO_HOSTS = {
    "quickbooks.api.intuit.com": "accounts.platform.intuit.com",
    "sandbox-quickbooks.api.intuit.com": "sandbox-accounts.platform.intuit.com",
}


class Quickbooks(Service):
    """The installation's QuickBooks Online company, as each person who connects it through the
    app of the installation. A sign-in acts as its Intuit user, with Intuit's scope
    com.intuit.quickbooks.accounting."""

    title = "QuickBooks Online"
    description = (
        "An app of yours on the Intuit Developer portal that people connect the company through. "
        "In My Hub, then App dashboard, open the app, then Keys and credentials. Take the "
        "Production keys for a company in production: Intuit shows them after it approves the "
        "Production Key questionnaire. Take the Development keys for a sandbox company. Add a "
        "redirect URI to the app: the address of this dashboard, then /api/oauth/callback. Paste "
        "the company ID of QuickBooks, the API host of its environment, and the Client ID and "
        "the Client secret here. Each person then connects the company in Settings, and Druks "
        "reads and changes all of its accounting data as that person."
    )
    host = "{api_host}"
    required = False

    class Settings(BaseModel):
        realm_id: str = Field(
            title="Company ID",
            description=(
                "Such as 1231434565226279. To see it, press Ctrl + Alt + ? in QuickBooks, or "
                "Control + Option + ? on a Mac."
            ),
        )
        api_host: str = Field(
            default="quickbooks.api.intuit.com",
            title="API host",
            description=(
                "quickbooks.api.intuit.com for a company in production, or "
                "sandbox-quickbooks.api.intuit.com for a sandbox company."
            ),
        )

        @field_validator("api_host")
        @classmethod
        def check_api_host(cls, api_host: str) -> str:
            # Each call sends the access token to this host.
            if api_host not in USERINFO_HOSTS:
                raise ValueError(
                    "The API host is quickbooks.api.intuit.com for a company in production, or "
                    "sandbox-quickbooks.api.intuit.com for a sandbox company."
                )
            return api_host

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://appcenter.intuit.com/connect/oauth2",
            token_endpoint="https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer",
            basic_auth=True,
            # The userinfo needs openid, profile and email.
            identity_scopes=("openid", "profile", "email"),
            identity_key="sub",
            # The Accounting API has this one scope. It reads and changes each record of the
            # company, so Druks cannot ask for less.
            access={"accounting": ("com.intuit.quickbooks.accounting",)},
        )

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            """The Intuit user of the sign-in, from Intuit's userinfo, and the name of the
            company of the card, from its CompanyInfo. An access token reaches the one company
            that the person connected, so QuickBooks refuses the read for another company."""
            row = await cls.service.get()
            api_host, realm_id = row.identity["api_host"], row.identity["realm_id"]
            userinfo = f"https://{USERINFO_HOSTS[api_host]}/v1/openid_connect/userinfo"
            user = await fetch_identity(userinfo, access_token)
            if not user.get("sub"):
                raise OauthExchangeError(
                    cls.service.slug, f"Druks read no user from {userinfo}", context={}
                )
            client = QuickbooksClient(api_host, realm_id, access_token)
            try:
                answer = await client.request("GET", f"/companyinfo/{quote(realm_id, safe='')}")
            except QuickbooksError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            except httpx.HTTPError as error:
                # The message of a transport error can quote a header, and so the access token.
                logger.warning("Druks could not reach QuickBooks: %s", type(error).__name__)
                raise OauthExchangeError(
                    cls.service.slug, "Druks could not reach QuickBooks", context={}
                ) from error
            return {
                "sub": user["sub"],
                "email": user["email"],
                "company_name": answer["CompanyInfo"]["CompanyName"],
            }

    @classmethod
    async def get_client(cls, connection) -> QuickbooksClient:
        """The QuickBooks calls of the sign-in ``connection``, as its Intuit user, in the company
        of the card."""
        row = await cls.get()
        token = await connection.get_access_token()
        return QuickbooksClient(row.identity["api_host"], row.identity["realm_id"], token)
