from dataclasses import replace

from pydantic import BaseModel, Field, SecretStr

from druks.services.meta import MetaOauth

from .client import FacebookPagesClient


class FacebookPages(MetaOauth):
    """The Facebook Pages that the person who installed manages. The grant holds the access
    token of each Page, and no token of the person."""

    description = (
        "Your Facebook Pages. Druks receives the comments on their posts and their messages in "
        "Messenger, and a workflow answers them. Paste the app ID of your Meta app as the "
        "client ID, its app secret as the client secret, and a verify token. Click Install, "
        "and sign in to Facebook as a person who manages each Page. Druks covers each Page "
        "that the person manages."
    )
    required = False

    class Settings(BaseModel):
        verify_token: SecretStr = Field(
            title="Verify token",
            description=(
                "A string of your choice. Give the same verify token to the callback URL "
                "/_external/facebook_pages/events/ of Druks in the webhooks of your Meta app."
            ),
        )

    class Authentication(MetaOauth.Authentication):
        oauth = replace(
            MetaOauth.Authentication.oauth,
            install_params={
                "scope": "pages_show_list,pages_manage_metadata,pages_read_engagement,"
                "pages_read_user_content,pages_manage_engagement,pages_messaging"
            },
        )
        subscribed_fields = ("feed", "messages", "message_echoes")
        no_page_reason = (
            "the person manages no Facebook Page. Install Facebook Pages as a person who "
            "manages the Page"
        )

        @classmethod
        def get_account(cls, page: dict) -> str:
            return page["id"]

    @classmethod
    async def get_client(cls) -> FacebookPagesClient:
        """The calls of the Pages of the card, with the grant of its install."""
        return FacebookPagesClient(await cls.get_access_tokens())
