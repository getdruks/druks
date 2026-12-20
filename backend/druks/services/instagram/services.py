import logging
from dataclasses import replace

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import OauthExchangeError, ServiceNotConnectedError
from druks.services.meta import MetaClient, MetaError, MetaOauth

from .client import InstagramClient

logger = logging.getLogger(__name__)


class Instagram(MetaOauth):
    """The Instagram professional accounts of the Facebook Pages of the person who installed.
    The grant holds the access token of the Page of each account, and no token of the person."""

    description = (
        "The Instagram professional accounts of your Facebook Pages. Druks receives their "
        "comments and messages, and a workflow answers them. Paste the app ID of your Meta app "
        "as the client ID, its app secret as the client secret, and a verify token. Click "
        "Install, and sign in to Facebook as a person who manages each Page. Druks covers each "
        "Instagram account that is linked to a Page that the person manages. An account with "
        "no Page cannot connect."
    )
    required = False

    class Settings(BaseModel):
        verify_token: SecretStr = Field(
            title="Verify token",
            description=(
                "A string of your choice. Give the same verify token to the callback URL "
                "/_external/instagram/events/ of Druks in the webhooks of your Meta app."
            ),
        )

    class Authentication(MetaOauth.Authentication):
        oauth = replace(
            MetaOauth.Authentication.oauth,
            install_params={
                "scope": "instagram_basic,instagram_manage_comments,instagram_manage_messages,"
                "pages_show_list,pages_read_engagement,pages_manage_metadata"
            },
        )

        @classmethod
        async def complete_install(cls, tokens: dict) -> dict:
            """Subscribe the Meta app to each Page that the person manages and that has a
            linked Instagram account. Keep the ID of each account on the card, and return the
            access token of the Page of each account for the grant. The token of a Page does
            not end, and the token of the person ends after about 60 days."""
            try:
                pages = [
                    page
                    for page in await MetaClient(tokens["access_token"]).list_pages()
                    if "MANAGE" in page.get("tasks", []) and "instagram_business_account" in page
                ]
                for page in pages:
                    await MetaClient(page["access_token"]).subscribe(page["id"])
            except MetaError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            except httpx.HTTPError as error:
                # The message of a transport error can quote a header, and so the access token.
                logger.warning("Druks could not reach Meta: %s", type(error).__name__)
                raise OauthExchangeError(
                    cls.service.slug, "Druks could not reach Meta", context={}
                ) from error
            if not pages:
                raise OauthExchangeError(
                    cls.service.slug,
                    "the person manages no Facebook Page with a linked Instagram account. Link "
                    "the Instagram account to a Page, and install Instagram as a person who "
                    "manages the Page",
                    context={},
                )
            access_tokens = {
                page["instagram_business_account"]["id"]: page["access_token"] for page in pages
            }
            row = await cls.service.get()
            row.identity = {**row.identity, "accounts": list(access_tokens)}
            return {"access_tokens": access_tokens}

    @classmethod
    async def get_client(cls) -> InstagramClient:
        """The calls of the Instagram accounts of the card, with the grant of its install."""
        grant = await cls.get_grant()
        if not grant:
            raise ServiceNotConnectedError(cls.slug)
        return InstagramClient(grant.secrets["access_tokens"])
