import logging
import re

import httpx
from pydantic import BaseModel, Field, field_validator

from druks.services import OauthExchangeError, Service, auth

from .client import ZendeskClient
from .exceptions import ZendeskError

logger = logging.getLogger(__name__)


class Zendesk(Service):
    """The installation's Zendesk account. Its grant acts as the Zendesk user who approved the
    install, with Zendesk's scopes read and tickets:write."""

    description = (
        "An OAuth client of your Zendesk account. A Zendesk admin creates it in Admin Center: "
        "Apps and integrations, then APIs, then OAuth clients. Choose the client kind "
        "Confidential, and add the redirect URL: the address of this dashboard, then "
        "/api/oauth/callback. Leave Allowed scopes empty, or give it read and tickets:write. "
        "Paste the subdomain of the account, the Identifier as the client ID, and the Secret as "
        "the client secret here. Then click Install, and approve as the Zendesk user that Druks "
        "acts as. Druks reads and changes what that user can reach. Zendesk no longer creates "
        "API tokens, so the card takes none."
    )
    host = "{subdomain}.zendesk.com"
    reads_outside_content = True
    required = False

    class Settings(BaseModel):
        subdomain: str = Field(
            title="Subdomain",
            description="Such as acme, the first part of https://acme.zendesk.com.",
        )

        @field_validator("subdomain")
        @classmethod
        def check_subdomain(cls, subdomain: str) -> str:
            # Each call sends the access token to this host, so the value is one name with no
            # dot, slash or port.
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", subdomain):
                raise ValueError(
                    "The subdomain must be only the first part of the address of your Zendesk, "
                    "such as acme in https://acme.zendesk.com."
                )
            return subdomain

    class Authentication(auth.Authentication):
        oauth = auth.Oauth(
            authorization_endpoint="https://{subdomain}.zendesk.com/oauth/authorizations/new",
            token_endpoint="https://{subdomain}.zendesk.com/oauth/tokens",
            # A search needs the broad read scope. Each write of the client is to a ticket.
            install_params={"scope": "read tickets:write"},
        )

        @classmethod
        async def get_install_endpoint(cls) -> str:
            """The page of the account where a Zendesk user approves the install."""
            return cls.oauth.authorization_endpoint.format(**(await cls.service.get()).identity)

        @classmethod
        async def complete_install(cls, tokens: dict) -> None:
            """Keep the name, the email and the role of the Zendesk user who approved the
            install, from ``GET /api/v2/users/me``."""
            row = await cls.service.get()
            client = ZendeskClient(row.identity["subdomain"], tokens["access_token"])
            try:
                user = (await client.request("GET", "/api/v2/users/me"))["user"]
            except ZendeskError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            except httpx.HTTPError as error:
                # The message of a transport error can quote a header, and so the access token.
                logger.warning("Druks could not reach Zendesk: %s", type(error).__name__)
                raise OauthExchangeError(
                    cls.service.slug, "Druks could not reach Zendesk", context={}
                ) from error
            row.identity = {
                **row.identity,
                "user_name": user["name"],
                "user_email": user["email"],
                "user_role": user["role"],
            }

    @classmethod
    async def get_client(cls) -> ZendeskClient:
        """The Zendesk calls of the user who approved the install."""
        row = await cls.get()
        return ZendeskClient(row.identity["subdomain"], await cls.get_access_token())
