from pydantic import BaseModel

from druks.services import Service, auth

from .client import ElevenlabsClient


class Elevenlabs(Service):
    """The installation's ElevenLabs workspace. Its API key calls each group of endpoints that
    the key permits, and its speech spends ElevenLabs credits, up to the credit limit of the
    key."""

    title = "ElevenLabs"
    description = (
        "An API key of your ElevenLabs workspace. In ElevenLabs, open "
        "[API Keys](https://elevenlabs.io/app/developers/api-keys), and create a key. Keep "
        "Restrict Key on. Give the key read access to User, which Druks checks the key with. "
        "Give it the access that your apps need: Text to Speech, and read access to Voices and "
        "Models. Set a credit limit on the key, so that it spends at most that many credits in "
        "a month. Paste the key as the API key here."
    )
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
