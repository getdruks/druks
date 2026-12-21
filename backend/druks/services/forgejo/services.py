import re

from pydantic import BaseModel, Field, SecretStr, field_validator

from druks.services import Service, auth

from .client import ForgejoClient


class Forgejo(Service):
    """The installation's Forgejo user, on the Forgejo host that the card names. Its access
    token acts as that user, with the scopes of the token, in each repository that the user
    can reach."""

    title = "Forgejo"
    description = (
        "An access token of a Forgejo host. As a Forgejo user that is a member of only the "
        "repositories that your apps use, open Settings → Applications, and generate a token "
        "with the scopes read:repository and read:user. Paste the token as the API key here. "
        "To receive the events of a repository, paste the secret of its webhook."
    )
    host = "{host}"
    required = False

    class Settings(BaseModel):
        host: str = Field(
            title="Host",
            description="The host name of your Forgejo, such as git.example.com.",
        )
        webhook_secret: SecretStr = Field(
            default=SecretStr(""),
            title="Webhook secret",
            description=(
                "The secret of the Forgejo webhook that sends events to "
                "/_external/forgejo/events/ of Druks. Leave it empty when Forgejo sends none."
            ),
        )

        @field_validator("host")
        @classmethod
        def _host_name(cls, host: str) -> str:
            # Each call goes to https://<host>/api/v1, and a box sends the token only to this
            # host, so the value is a host name with no scheme, path or port.
            if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", host):
                raise ValueError(
                    "The host must be a host name, such as git.example.com, with no https://, "
                    "path or port."
                )
            return host

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The login of the user of the token, from ``GET /user`` on the host."""
        client = ForgejoClient(settings.host, settings.api_key.get_secret_value())
        with client.connecting():
            user = await client.request("GET", "/user")
        return {"login": user["login"]}

    @classmethod
    async def get_client(cls) -> ForgejoClient:
        """The client for the token on the card, on its host."""
        card = await cls.get()
        return ForgejoClient(card.identity["host"], card.secrets["api_key"])
