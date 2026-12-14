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
    description = (
        "An API key of your fal account. Sign in to fal, and pick the account that pays for "
        "your requests in the top-right corner of the dashboard: your own or a team. On the "
        "[Keys](https://fal.ai/dashboard/keys) page, click Create Key. Choose the API preset, "
        "or a custom policy with models:requests:submit, models:requests:read and "
        "models:requests:cancel. The key acts as the account, and fal bills its requests to "
        "the account. Paste the key as the API key here."
    )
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
