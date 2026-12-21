from pydantic import BaseModel

from druks.secrets.models import VaultSecret
from druks.services import Service, auth

from .client import ClickupClient


class Clickup(Service):
    """The installation's ClickUp token. It acts as the person who made it, in each workspace
    of that person, with that person's permissions."""

    title = "ClickUp"
    description = (
        "A personal API token of a ClickUp account. Sign in to ClickUp as the person that your "
        "apps act as. Click the avatar at the upper right, then Settings, then Apps. Under API "
        "Token, click Generate, then Copy. The token acts as that person, in each workspace of "
        "the person, with each permission of the person. ClickUp gives no token with less, so "
        "pick a person who reaches only the lists that your apps use. Paste the token as the "
        "API key here."
    )
    host = "api.clickup.com"
    reads_outside_content = True
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login: VaultSecret) -> str:
            return login.secrets["api_key"]

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username and the email of the person of the token, from ``GET /api/v2/user``."""
        client = ClickupClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            answer = await client.request("GET", "/user")
        return {"username": answer["user"]["username"], "email": answer["user"]["email"]}

    @classmethod
    async def get_client(cls) -> ClickupClient:
        """The ClickUp calls of the personal API token that the card holds."""
        return ClickupClient(cls.host, (await cls.get()).secrets["api_key"])
