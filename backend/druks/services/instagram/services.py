from dataclasses import replace

from pydantic import BaseModel, Field, SecretStr

from druks.services.meta import MetaOauth

from .client import InstagramClient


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
        page_fields = ("instagram_business_account",)
        subscribed_fields = ("feed",)
        no_page_reason = (
            "the person manages no Facebook Page with a linked Instagram account. Link the "
            "Instagram account to a Page, and install Instagram as a person who manages the Page"
        )

        @classmethod
        def get_account(cls, page: dict) -> str:
            return page.get("instagram_business_account", {}).get("id", "")

    @classmethod
    async def get_client(cls) -> InstagramClient:
        """The calls of the Instagram accounts of the card, with the grant of its install."""
        return InstagramClient(await cls.get_access_tokens())
