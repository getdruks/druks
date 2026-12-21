from pydantic import BaseModel

from druks.services import Service, auth

from .client import BrowserbaseClient


class Browserbase(Service):
    """The installation's Browserbase project. Its API key acts on the whole project: it starts,
    reads and releases the browser sessions of the project, and makes its contexts."""

    description = (
        "The API key of a Browserbase project. Each project has one key, and the key acts on "
        "the whole project. So have an admin of your Browserbase organization make a project "
        "for your apps alone. Open the [Settings](https://www.browserbase.com/settings) of "
        "that project in Browserbase, and copy the API key. Paste it as the API key here."
    )
    host = "api.browserbase.com"
    reads_outside_content = True
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey(header="x-bb-api-key")

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the project of the key, from ``GET /v1/projects``. The key belongs to one
        project, so the list holds that project alone."""
        client = BrowserbaseClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            [project] = await client.request("GET", "/projects")
        return {"project_name": project["name"]}

    @classmethod
    async def get_client(cls) -> BrowserbaseClient:
        """The Browserbase calls of the API key that the card holds."""
        return BrowserbaseClient(cls.host, (await cls.get()).secrets["api_key"])
