from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

from druks.services import Service, auth

from .client import PostizClient


class Postiz(Service):
    """One organization of a Postiz. Its API key acts as the whole organization, on each
    channel that it connected."""

    description = (
        "The public API key of one Postiz organization. In Postiz, open Settings, then "
        "Developers, then Public API, and copy the key. Paste it as the API key here, with "
        "the API URL of the Postiz."
    )
    # The API URL holds a path, /api on a Postiz that runs from its image, so get_host
    # reads the host out of it.
    host = "{api_url}"
    required = False

    class Settings(BaseModel):
        api_url: str = Field(
            title="API URL",
            description=(
                "https://api.postiz.com for Postiz Cloud, or the NEXT_PUBLIC_BACKEND_URL of "
                "the Postiz that you run, such as https://postiz.example.com/api. A Postiz "
                "that you run must be v2.25.0 or later."
            ),
        )

        @field_validator("api_url")
        @classmethod
        def _https_with_no_slash(cls, api_url: str) -> str:
            # Each call sends the key to <api_url>/public/v1, so the key never crosses
            # plain http.
            api_url = api_url.strip().rstrip("/")
            parts = urlsplit(api_url)
            if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
                raise ValueError(
                    "The API URL must be an https:// address, such as https://api.postiz.com."
                )
            return api_url

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey(header="authorization")

    @classmethod
    async def get_host(cls) -> str:
        return urlsplit(await super().get_host()).hostname

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the organization of the key, from ``GET /public/v1/me``."""
        client = PostizClient(settings.api_url, settings.api_key.get_secret_value())
        with client.connecting():
            me = await client.get_me()
        return {"organization_name": me["organization"]["name"]}

    @classmethod
    async def get_client(cls) -> PostizClient:
        """The public API of the organization of the key that the card holds."""
        card = await cls.get()
        return PostizClient(card.identity["api_url"], card.secrets["api_key"])
