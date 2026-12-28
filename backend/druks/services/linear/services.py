import logging
from typing import Any

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, ServiceConnectError, auth
from druks.services.exceptions import ServiceStoppedError

from .client import LINEAR_AUTHORITY, LINEAR_GRAPHQL_URL, LinearClient

logger = logging.getLogger(__name__)

_VERIFY_TIMEOUT = 10.0


class Linear(Service):
    description = "Reads and updates your tickets."
    docs = "https://docs.druks.ai/configuration#ticketing-integrations"
    required = False
    mcp_host = "mcp.linear.app"

    class Settings(BaseModel):
        webhook_secret: SecretStr = Field(title="Webhook secret")

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()
        oauth = auth.Oauth(
            authorization_endpoint="https://linear.app/oauth/authorize",
            token_endpoint="https://api.linear.app/oauth/token",
            # A fresh sign-in by the same Linear user updates their row.
            identity_key="subject",
            # The app installs as itself; a person signs in as themselves.
            install_params={"actor": "app", "scope": "read,write"},
        )

        @classmethod
        def get_consent_query(cls, scopes: tuple[str, ...]) -> dict[str, str]:
            """Linear joins scopes with commas."""
            return {"scope": ",".join(scopes)}

        @classmethod
        def get_authority(cls) -> str:
            return LINEAR_AUTHORITY

        @classmethod
        async def get_identity(cls, access_token: str) -> dict[str, Any]:
            """The person behind a user token, keyed the way ``Account.lookup`` finds them."""
            async with httpx.AsyncClient(timeout=_VERIFY_TIMEOUT) as client:
                response = await client.post(
                    LINEAR_GRAPHQL_URL,
                    json={"query": "{ viewer { id name email } }"},
                    headers={"Authorization": f"Bearer {access_token}"},
                )
            response.raise_for_status()
            viewer = response.json()["data"]["viewer"]
            return {
                "authority": cls.get_authority(),
                "subject": viewer["id"],
                "name": viewer["name"],
                "email": viewer["email"],
            }

        @classmethod
        def is_grant_revoked(cls, response: httpx.Response) -> bool:
            # The manager refuses the refresh of an installation that Linear revoked.
            return response.status_code != 200 and response.json().get("error") in (
                "invalid_grant",
                "access_denied",
            )

    @classmethod
    async def get_client(cls) -> LinearClient:
        row = await cls.get()
        if "api_key" in row.secrets:
            return LinearClient(authorization=row.secrets["api_key"])
        return LinearClient(authorization=f"Bearer {await cls.get_access_token()}")

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict[str, Any]:
        facts = {}
        if settings.api_key:
            refusal = "Linear did not accept this API key."
            try:
                async with httpx.AsyncClient(timeout=_VERIFY_TIMEOUT) as client:
                    response = await client.post(
                        LINEAR_GRAPHQL_URL,
                        json={"query": "{ viewer { name } organization { name } }"},
                        headers={"Authorization": settings.api_key.get_secret_value()},
                    )
                response.raise_for_status()
                data = response.json()["data"]
                facts = {"actor": data["viewer"]["name"], "workspace": data["organization"]["name"]}
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 401:
                    raise ServiceStoppedError(refusal) from error
                raise ServiceConnectError(refusal) from error
            except Exception as error:  # noqa: BLE001 — any auth/transport failure is a rejected paste
                logger.warning("Linear service-identity connect rejected: %s", type(error).__name__)
                raise ServiceConnectError(refusal) from error
        return facts
