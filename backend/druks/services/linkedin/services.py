import logging

import httpx
from pydantic import BaseModel, Field

from druks.services import OauthExchangeError, Service, auth

from .client import LinkedinClient
from .exceptions import LinkedinError

logger = logging.getLogger(__name__)


class Linkedin(Service):
    title = "LinkedIn"
    description = (
        "Your LinkedIn developer app, with the Community Management API, and your Page. In the "
        "Auth tab of the app, add the redirect URL: the address of this dashboard, then "
        "/api/oauth/callback. Paste the ID of the app, the organization ID of the Page, the "
        "Client ID and the Primary Client Secret here, and save. In the Webhooks tab of the "
        "app, register the address /_external/linkedin/events/ of Druks. Then click Install, "
        "and approve as an administrator of the Page. Druks sends nothing to the Page."
    )
    required = False

    class Settings(BaseModel):
        application_id: str = Field(
            title="Application ID",
            description=(
                "The number in the address of your app in the LinkedIn Developer Portal, such "
                "as 212345678 in https://www.linkedin.com/developers/apps/212345678/auth."
            ),
        )
        organization_id: str = Field(
            title="Organization ID",
            description=(
                "The number in the address of the admin view of your Page, such as 2414183 in "
                "https://www.linkedin.com/company/2414183/admin/."
            ),
        )

    class Authentication(auth.Authentication):
        oauth = auth.Oauth(
            authorization_endpoint="https://www.linkedin.com/oauth/v2/authorization",
            token_endpoint="https://www.linkedin.com/oauth/v2/accessToken",
            install_params={"scope": "rw_organization_admin r_organization_social_feed"},
        )

        @classmethod
        async def complete_install(cls, tokens: dict) -> None:
            row = await cls.service.get()
            client = LinkedinClient(tokens["access_token"], row.identity["organization_id"])
            try:
                await client.subscribe(
                    row.identity["application_id"], await client.get_administrator()
                )
            except LinkedinError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            except httpx.HTTPError as error:
                # The message of a transport error can quote a header, and so the access token.
                logger.warning("Druks could not reach LinkedIn: %s", type(error).__name__)
                raise OauthExchangeError(
                    cls.service.slug, "Druks could not reach LinkedIn", context={}
                ) from error

    @classmethod
    async def get_client(cls) -> LinkedinClient:
        return LinkedinClient(
            await cls.get_access_token(), (await cls.get()).identity["organization_id"]
        )
