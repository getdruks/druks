from pydantic import BaseModel

from druks.services import Service, auth

from .client import ElevenlabsClient


class Elevenlabs(Service):
    """The installation's ElevenLabs workspace. Its API key calls each group of endpoints that
    the key permits, and its speech spends ElevenLabs credits, up to the credit limit of the
    key."""

    title = "ElevenLabs"
    description = "Turns text into speech with ElevenLabs."
    docs = "https://docs.druks.ai/services/elevenlabs#connect-an-api-key"
    host = "api.elevenlabs.io"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey(header="xi-api-key")

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The email of the user of the key and the tier of the user's subscription, from
        ``GET /v1/user``, which needs read access to User."""
        client = ElevenlabsClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            user = await client.request("GET", "/v1/user")
        return {"email": user["email"], "tier": user["subscription"]["tier"]}

    @classmethod
    async def get_client(cls) -> ElevenlabsClient:
        """The ElevenLabs calls of the API key that the card holds."""
        return ElevenlabsClient(cls.host, (await cls.get()).secrets["api_key"])
