from pydantic import BaseModel

from druks.secrets.models import VaultSecret
from druks.services import Service, auth

from .client import DeepgramClient


class Deepgram(Service):
    """The installation's Deepgram API key. It acts in its project with each permission of its
    role, and each transcription spends the credits of the project."""

    description = "Turns recordings into text with Deepgram."
    docs = "https://docs.druks.ai/services/deepgram#connect-an-api-key"
    host = "api.deepgram.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login: VaultSecret) -> str:
            return f"Token {login.secrets['api_key']}"

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The names of the projects of the key, from ``GET /v1/projects``."""
        client = DeepgramClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            answer = await client.request("GET", "/v1/projects")
        return {"projects": ", ".join(project["name"] for project in answer["projects"])}

    @classmethod
    async def get_client(cls) -> DeepgramClient:
        """The Deepgram calls of the API key that the card holds."""
        return DeepgramClient(cls.host, (await cls.get()).secrets["api_key"])
