from pydantic import BaseModel, Field

from druks.services import Service, auth

from .client import NeonClient


class Neon(Service):
    """The installation's Neon project. Its API key manages the branches of the project, and
    each other project that the key reaches."""

    description = (
        "A project-scoped API key of your Neon organization. An admin of the organization "
        "opens Settings → API keys of the organization in the "
        "[Neon Console](https://console.neon.tech), clicks Create new, selects Project-scoped, "
        "and picks the project that your apps use. The key reads, changes and deletes each "
        "branch, compute, database and Postgres role of that project, and reaches no other "
        "project. Paste the key as the API key here. A personal or an organization API key "
        "works too, but it reaches each project of its user or of the organization."
    )
    host = "console.neon.tech"
    required = False

    class Settings(BaseModel):
        project_id: str = Field(
            title="Project ID",
            description=(
                "Such as dry-heart-13671059, from Settings → General of the project in the "
                "Neon Console. Each call of an app goes to this project."
            ),
        )

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the project, from ``GET /projects/{project_id}``."""
        client = NeonClient(cls.host, settings.api_key.get_secret_value(), settings.project_id)
        with client.connecting():
            project = await client.get_project()
        return {"project_name": project["name"]}

    @classmethod
    async def get_client(cls) -> NeonClient:
        """The Neon calls of the API key that the card holds, on the project of the card."""
        card = await cls.get()
        return NeonClient(cls.host, card.secrets["api_key"], card.identity["project_id"])
