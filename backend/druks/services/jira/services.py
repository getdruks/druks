import asyncio
import logging
from typing import Any

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import ServiceConnectError
from druks.services.atlassian import Atlassian
from druks.services.atlassian.constants import SERVICE_ACCOUNT_DOMAIN
from druks.services.base import Connection

from .client import JIRA_AUTHORITY, JiraClient
from .exceptions import JiraAPIError

logger = logging.getLogger(__name__)

_VERIFY_TIMEOUT = 10.0
# Each agent call waits for the read of the facts, so a slow Jira must not hold it.
_FACTS_TIMEOUT = 10.0


class Jira(Atlassian):
    description = (
        "The Jira Cloud identity druks reads and updates tickets as; its webhook "
        "secret authenticates Automation deliveries. The API key is an Atlassian API token."
    )
    required = False
    mcp_host = "mcp.atlassian.com"

    class Settings(BaseModel):
        base_url: str = Field(title="Base URL", description="Base URL of the Jira Cloud site.")
        email: str = Field(
            title="Email",
            description=(
                "The Atlassian account that owns the token. A service account's is its "
                f"address at {SERVICE_ACCOUNT_DOMAIN}."
            ),
        )
        webhook_secret: SecretStr = Field(title="Webhook secret")

    class Authentication(Atlassian.Authentication):
        @classmethod
        def get_authority(cls) -> str:
            # Each person connects a grant at Atlassian's MCP server, under this issuer.
            return JIRA_AUTHORITY

    @classmethod
    async def get_facts(cls, connection: Connection) -> dict[str, str | list[str]]:
        """Each project that the card's account can browse, by its key, with the statuses of
        its issue types. ``connection`` is the card: a person's Atlassian grant is for
        Atlassian's MCP server, and Jira's REST API does not take it."""
        login = connection.row
        client = JiraClient(
            base_url=login.identity["base_url"],
            email=login.identity["email"],
            api_key=login.secrets["api_key"],
            timeout=_FACTS_TIMEOUT,
        )
        try:
            projects = await client.list_projects()
            async with asyncio.TaskGroup() as group:
                reads = [
                    group.create_task(client.list_project_statuses(project["key"]))
                    for project in projects
                ]
        except* (JiraAPIError, httpx.HTTPError) as errors:
            # The log of a failed read names the type of Jira's error, such as JiraAPIError or
            # ReadTimeout, not the group.
            raise errors.exceptions[0] from None
        finally:
            await client.aclose()
        facts = {}
        for project, read in zip(projects, reads, strict=True):
            statuses = (
                status["name"] for issue_type in read.result() for status in issue_type["statuses"]
            )
            # The key comes first, so that the cap of a line never cuts it.
            facts[f"{project['key']} ({project['name']}) statuses"] = list(dict.fromkeys(statuses))
        return facts

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict[str, Any]:
        client = JiraClient(
            base_url=settings.base_url,
            email=settings.email,
            api_key=settings.api_key.get_secret_value(),
            timeout=_VERIFY_TIMEOUT,
        )
        try:
            facts = {"display_name": (await client.get_myself())["displayName"]}
        except Exception as error:  # noqa: BLE001 — any auth/transport failure is a rejected paste
            logger.warning("Jira service-identity connect rejected: %s", type(error).__name__)
            raise ServiceConnectError(
                "Jira did not accept these credentials — check the base URL, email, and API token."
            ) from error
        finally:
            await client.aclose()
        return facts
