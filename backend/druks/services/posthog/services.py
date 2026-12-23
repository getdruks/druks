import re

from pydantic import BaseModel, Field, field_validator

from druks.services import Service, auth

from .client import PosthogClient


class Posthog(Service):
    """The installation's PostHog project. Its personal API key acts as the PostHog user who
    created it, with the scopes of the key, in the projects that the key reaches."""

    title = "PostHog"
    description = "Reads insights and runs queries in one PostHog project."
    docs = "https://docs.druks.ai/services/posthog#connect-a-personal-api-key"
    host = "{api_host}"
    required = False

    class Settings(BaseModel):
        api_host: str = Field(
            title="API host",
            description=(
                "us.posthog.com for US Cloud, eu.posthog.com for EU Cloud, or the host of the "
                "PostHog that you run yourself."
            ),
        )
        project_id: str = Field(
            title="Project ID",
            pattern=r"^[1-9][0-9]*$",
            description="Such as 12345 in https://us.posthog.com/project/12345.",
        )

        @field_validator("api_host")
        @classmethod
        def _host_name(cls, api_host: str) -> str:
            # Each call goes to https://<api_host>/api/, and a box sends the key only to this
            # host, so the value is a host name with no scheme, path or port.
            if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", api_host):
                raise ValueError(
                    "The API host must be a host name, such as us.posthog.com, with no "
                    "https://, path or port."
                )
            return api_host

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the project, from ``GET /api/projects/{project_id}/``, which needs the
        scope project:read. PostHog refuses a key that does not reach the project."""
        client = PosthogClient(
            settings.api_host, settings.project_id, settings.api_key.get_secret_value()
        )
        with client.connecting():
            project = await client.get_project()
        return {"project_name": project["name"]}

    @classmethod
    async def get_client(cls) -> PosthogClient:
        """The PostHog calls of the personal API key that the card holds, in its project."""
        card = await cls.get()
        return PosthogClient(
            card.identity["api_host"], card.identity["project_id"], card.secrets["api_key"]
        )
