from pydantic import BaseModel

from druks.services import Service, auth

from .client import AsanaClient


class Asana(Service):
    """The installation's Asana user. Its personal access token acts as that user, with each
    permission of the user, in each workspace of the user."""

    description = "Reads, creates and updates tasks in Asana."
    docs = "https://docs.druks.ai/services/asana#connect-a-personal-access-token"
    host = "app.asana.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The email of the user of the token and the names of the user's workspaces, from
        ``GET /users/me``."""
        client = AsanaClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            answer = await client.request(
                "GET", "/users/me", params={"opt_fields": "email,workspaces.name"}
            )
        user = answer["data"]
        return {
            "email": user["email"],
            "workspaces": ", ".join(workspace["name"] for workspace in user["workspaces"]),
        }

    @classmethod
    async def get_client(cls) -> AsanaClient:
        """The Asana calls of the personal access token that the card holds."""
        return AsanaClient(cls.host, (await cls.get()).secrets["api_key"])
