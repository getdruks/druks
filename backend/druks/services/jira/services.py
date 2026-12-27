import logging
from typing import Any

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import ServiceConnectError
from druks.services.atlassian import Atlassian
from druks.services.atlassian.constants import SERVICE_ACCOUNT_DOMAIN
from druks.services.exceptions import ServiceStoppedError

from .client import JIRA_AUTHORITY, JiraClient
from .exceptions import JiraAPIError

logger = logging.getLogger(__name__)

_VERIFY_TIMEOUT = 10.0


class Jira(Atlassian):
    description = "Reads and updates your Jira Cloud tickets."
    docs = "https://docs.druks.ai/configuration#ticketing-integrations"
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
    async def verify(cls, settings: BaseModel) -> dict[str, Any]:
        token = settings.api_key.get_secret_value()
        basic_auth = httpx.BasicAuth(settings.email, token)
        refusal = (
            "Jira did not accept these credentials — check the base URL, email, and API token."
        )
        try:
            async with httpx.AsyncClient(timeout=_VERIFY_TIMEOUT, auth=basic_auth) as wire:
                client = JiraClient(
                    base_url=settings.base_url, email=settings.email, api_key=token, client=wire
                )
                facts = {"display_name": (await client.get_myself())["displayName"]}
        except JiraAPIError as error:
            if error.status_code == 401:
                raise ServiceStoppedError(refusal) from error
            raise ServiceConnectError(refusal) from error
        except Exception as error:  # noqa: BLE001 — any auth/transport failure is a rejected paste
            logger.warning("Jira service-identity connect rejected: %s", type(error).__name__)
            raise ServiceConnectError(refusal) from error
        return facts
