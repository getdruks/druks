from pydantic import BaseModel, Field, field_validator

from druks.services import Service, auth

from .client import PosthogClient


class Posthog(Service):
    """The installation's PostHog project. Its personal API key acts as the PostHog user who
    created it, with the scopes of the key, in the projects that the key reaches."""

    title = "PostHog"
    # No host: a project is on PostHog's US Cloud or on its EU Cloud, each with a host of its own.
    description = (
        "A personal API key of a PostHog user, and the project that your apps read. Sign in to "
        "PostHog as the user that your apps act as. Open Settings, then Personal API keys, and "
        "click + Create a personal API Key. Limit the key to the project, and give it only the "
        "scopes project:read, insight:read and query:read. Paste the key as the API key here. "
        "The project token does not work. The PostHog URL and the project ID are in the "
        "address of the project in your browser, such as https://us.posthog.com/project/12345. "
        "Druks keeps the key on the app server, and no sandbox gets it."
    )
    required = False

    class Settings(BaseModel):
        url: str = Field(
            title="PostHog URL",
            description=(
                "https://us.posthog.com for US Cloud, or https://eu.posthog.com for EU Cloud."
            ),
        )
        project_id: str = Field(
            title="Project ID",
            pattern=r"^[1-9][0-9]*$",
            description="Such as 12345 in https://us.posthog.com/project/12345.",
        )

        @field_validator("url")
        @classmethod
        def _us_or_eu_cloud(cls, url: str) -> str:
            # Each call sends the personal API key to this address, so the card takes only the
            # addresses of PostHog's two clouds.
            url = url.removesuffix("/")
            if url not in ("https://us.posthog.com", "https://eu.posthog.com"):
                raise ValueError(
                    "The PostHog URL must be https://us.posthog.com or https://eu.posthog.com."
                )
            return url

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the project, from ``GET /api/projects/{project_id}/``, which needs the
        scope project:read. PostHog refuses a key that does not reach the project."""
        client = PosthogClient(
            settings.url, settings.project_id, settings.api_key.get_secret_value()
        )
        with client.connecting():
            project = await client.get_project()
        return {"project_name": project["name"]}

    @classmethod
    async def get_client(cls) -> PosthogClient:
        """The PostHog calls of the personal API key that the card holds, in its project."""
        card = await cls.get()
        return PosthogClient(
            card.identity["url"], card.identity["project_id"], card.secrets["api_key"]
        )
