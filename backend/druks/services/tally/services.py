from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, auth

from .client import TallyClient


class Tally(Service):
    """The installation's Tally connection. Its API key acts as the Tally user who made it, on
    each form that the user can open."""

    description = (
        "An API key of a Tally user. In Tally, open Settings, then "
        "[API keys](https://tally.so/settings/api-keys), and click Create API key. The key "
        "acts as that user, on each form that the user can open. Tally gives a key no "
        "narrower permission. Paste the key as the API key here, and make up a webhook "
        "signing secret, such as 32 random characters."
    )
    host = "api.tally.so"
    reads_outside_content = True
    required = False

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(
            title="Webhook signing secret",
            description=(
                "A secret that you make up. Druks gives it to each webhook that an app adds "
                "to a form. Give it to each webhook that you add in Tally to "
                "/_external/tally/events/ of Druks."
            ),
        )

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The email of the Tally user of the API key, from ``GET /users/me``."""
        client = TallyClient(
            cls.host,
            settings.api_key.get_secret_value(),
            settings.webhook_secret.get_secret_value(),
        )
        with client.connecting():
            user = await client.request("GET", "/users/me")
        return {"email": user["email"]}

    @classmethod
    async def get_client(cls) -> TallyClient:
        """The Tally calls of the API key that the card holds."""
        row = await cls.get()
        return TallyClient(cls.host, row.secrets["api_key"], row.secrets["webhook_secret"])
