import base64
import logging
from typing import Any

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.secrets.models import VaultSecret
from druks.services import Service, ServiceConnectError, auth

from .client import JIRA_AUTHORITY, SERVICE_ACCOUNT_DOMAIN, JiraClient

logger = logging.getLogger(__name__)

_VERIFY_TIMEOUT = 10.0


class Jira(Service):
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

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authority(cls) -> str:
            # Each person connects a grant at Atlassian's MCP server, under this issuer.
            return JIRA_AUTHORITY

        @classmethod
        def get_authorization(cls, login: VaultSecret) -> str:
            # Atlassian's MCP server takes a person's token as Basic auth and a service
            # account's key as a bearer token.
            email = login.identity["email"]
            token = login.secrets["api_key"]
            if email.endswith(f"@{SERVICE_ACCOUNT_DOMAIN}"):
                return f"Bearer {token}"
            return f"Basic {base64.b64encode(f'{email}:{token}'.encode()).decode()}"

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict[str, Any]:
        token = settings.api_key.get_secret_value()
        basic_auth = httpx.BasicAuth(settings.email, token)
        try:
            async with httpx.AsyncClient(timeout=_VERIFY_TIMEOUT, auth=basic_auth) as wire:
                client = JiraClient(
                    base_url=settings.base_url, email=settings.email, api_key=token, client=wire
                )
                facts = {"display_name": (await client.get_myself())["displayName"]}
        except Exception as error:  # noqa: BLE001 — any auth/transport failure is a rejected paste
            logger.warning("Jira service-identity connect rejected: %s", type(error).__name__)
            raise ServiceConnectError(
                "Jira did not accept these credentials — check the base URL, email, and API token."
            ) from error
        return facts
