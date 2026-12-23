from pydantic import BaseModel

from druks.secrets.models import VaultSecret
from druks.services import Service, auth

from .client import FalClient

# fal's queue has no call that checks a key alone. Its Platform API takes the same key.
PLATFORM_API_HOST = "api.fal.ai"


class Fal(Service):
    """The installation's fal account, a person's or a team's. Its API key runs models as the
    account, with the permissions of the key, and fal bills the requests of the key to the
    account."""

    title = "fal"
    description = "Runs models on fal."
    docs = "https://docs.druks.ai/services/fal#connect-an-api-key"
    host = "queue.fal.run"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login: VaultSecret) -> str:
            return f"Key {login.secrets['api_key']}"

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the key with ``GET /v1/models/pricing`` of fal's Platform API, which needs no
        permission of the key and runs no model. fal names no account in its answer, so the
        card keeps no fact."""
        client = FalClient(PLATFORM_API_HOST, settings.api_key.get_secret_value())
        with client.connecting():
            await client.request(
                "GET", "/v1/models/pricing", params={"endpoint_id": "fal-ai/flux/dev"}
            )
        return {}

    @classmethod
    async def get_client(cls) -> FalClient:
        """The fal calls of the API key that the card holds."""
        return FalClient(cls.host, (await cls.get()).secrets["api_key"])
