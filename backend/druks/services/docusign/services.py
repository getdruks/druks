import logging
import re
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field, ValidationInfo, field_validator

from druks.services import OauthExchangeError, Service, auth

from .client import DocusignClient
from .exceptions import DocusignError

logger = logging.getLogger(__name__)


class Docusign(Service):
    """The installation's Docusign account, as each person who signs in through the app of the
    installation. A sign-in acts as its Docusign user, with Docusign's scopes signature and
    extended."""

    description = (
        "An app of your Docusign account that people sign in through. On the Apps and Keys page "
        "of the account, add a secret key to the app, and add the redirect URI: the address of "
        "this dashboard, then /api/oauth/callback. For an account in production, promote the "
        "integration key of the app with Go-Live first. Paste the API Account ID, the server of "
        "the Account Base URI, the account server, the integration key as the client ID, and the "
        "secret key as the client secret here. Each person then signs in to Docusign in "
        "Settings, and Druks can do in the account what that person can do."
    )
    host = "{server}.docusign.net"
    reads_outside_content = True
    required = False

    class Settings(BaseModel):
        account_id: str = Field(
            title="API Account ID",
            description="The API Account ID on the Apps and Keys page of the account.",
        )
        server: str = Field(
            title="Server",
            description=(
                "Such as na3, the first part of the Account Base URI https://na3.docusign.net "
                "on the Apps and Keys page. It is demo in the developer environment."
            ),
        )
        account_server: str = Field(
            default="account.docusign.com",
            # The validator checks the default too, so the server demo needs account-d.
            validate_default=True,
            title="Account server",
            description=(
                "account.docusign.com for an account in production, or account-d.docusign.com "
                "for an account of the developer environment."
            ),
        )

        @field_validator("server")
        @classmethod
        def check_server(cls, server: str) -> str:
            # Each call sends the access token to this host, so the value is one name with no
            # dot, slash or port.
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", server):
                raise ValueError(
                    "The server must be only the first part of the Account Base URI of your "
                    "Docusign account, such as na3 in https://na3.docusign.net."
                )
            return server

        @field_validator("account_server")
        @classmethod
        def check_account_server(cls, account_server: str, info: ValidationInfo) -> str:
            # People sign in at this server, and only an account of the developer environment
            # has the server demo, so the two name one environment.
            demo = info.data.get("server") == "demo"
            if account_server != ("account-d.docusign.com" if demo else "account.docusign.com"):
                raise ValueError(
                    "The account server is account-d.docusign.com for the server demo of the "
                    "developer environment, and account.docusign.com for a server in production."
                )
            return account_server

    class Authentication(auth.Authentication):
        sign_in = auth.SignIn(
            authorization_endpoint="https://{account_server}/oauth/auth",
            token_endpoint="https://{account_server}/oauth/token",
            basic_auth=True,
            # Each call needs signature. With extended, each refresh gives a refresh token with a
            # full lifetime, so a sign-in that calls keep using does not expire.
            identity_scopes=("signature", "extended"),
            identity_key="sub",
            access={"signature": ("signature",)},
        )

        @classmethod
        async def get_identity(cls, access_token: str) -> dict:
            """The Docusign user of the sign-in, from ``GET /oauth/userinfo``. Druks takes the
            sign-in only from a user of the account of the card, on the server of the card."""
            card = await cls.service.get()
            client = DocusignClient(f"https://{card.identity['account_server']}", access_token)
            try:
                user = await client.request("GET", "/oauth/userinfo")
            except DocusignError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            except httpx.HTTPError as error:
                # The message of a transport error can quote a header, and so the access token.
                logger.warning("Druks could not reach Docusign: %s", type(error).__name__)
                raise OauthExchangeError(
                    cls.service.slug, "Druks could not reach Docusign", context={}
                ) from error
            account_id, server = card.identity["account_id"], card.identity["server"]
            accounts = {account["account_id"]: account for account in user["accounts"]}
            account = accounts.get(account_id)
            if not account:
                raise OauthExchangeError(
                    cls.service.slug,
                    f"{user['email']} is not a user of the Docusign account {account_id}. Sign in "
                    "as a user of that account, or paste the API Account ID of the Apps and Keys "
                    "page on the card",
                    context={},
                )
            if httpx.URL(account["base_uri"]).host != f"{server}.docusign.net":
                raise OauthExchangeError(
                    cls.service.slug,
                    f"The Docusign account {account_id} is at {account['base_uri']}, not at "
                    f"https://{server}.docusign.net. Paste the server of its Account Base URI on "
                    "the card",
                    context={},
                )
            return {
                "sub": user["sub"],
                "email": user["email"],
                "name": user["name"],
                "account_name": account["account_name"],
            }

    @classmethod
    async def get_client(cls, connection) -> DocusignClient:
        """The Docusign calls of the sign-in ``connection``, as its user, in the account of the
        card."""
        card = await cls.get()
        account_id = quote(card.identity["account_id"], safe="")
        url = f"https://{card.identity['server']}.docusign.net/restapi/v2.1/accounts/{account_id}"
        return DocusignClient(url, await connection.get_access_token())
