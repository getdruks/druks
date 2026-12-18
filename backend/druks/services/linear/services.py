import logging
from typing import Any

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, ServiceConnectError, auth
from druks.services.base import Connection
from druks.services.exceptions import OauthExchangeError

from .client import LINEAR_AUTHORITY, LINEAR_GRAPHQL_URL, LinearClient
from .exceptions import LinearAPIError

logger = logging.getLogger(__name__)

_VERIFY_TIMEOUT = 10.0
# Each agent call waits for the read of the facts, so a slow Linear must not hold it.
_FACTS_TIMEOUT = 10.0


class Linear(Service):
    description = (
        "The Linear identity druks reads and updates tickets as; its webhook "
        "secret verifies inbound deliveries."
    )
    required = False
    mcp_host = "mcp.linear.app"
    is_in_people_map = True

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
        async def complete_install(cls, tokens: dict[str, Any]) -> None:
            client = LinearClient(authorization=f"Bearer {tokens['access_token']}")
            try:
                workspace = await client.get_workspace_name()
            except LinearAPIError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            except httpx.HTTPError as error:
                # The message of a transport error can quote a header, and so the access token.
                logger.warning("Druks could not reach Linear: %s", type(error).__name__)
                raise OauthExchangeError(
                    cls.service.slug, "Druks could not reach Linear", context={}
                ) from error
            finally:
                await client.aclose()
            row = await cls.service.get()
            row.identity = {**row.identity, "workspace": workspace}

        @classmethod
        def is_grant_revoked(cls, response: httpx.Response) -> bool:
            # The manager refuses the refresh of an installation that Linear revoked.
            return response.status_code != 200 and response.json().get("error") in (
                "invalid_grant",
                "access_denied",
            )

    @classmethod
    async def get_client(
        cls, connection: Connection | None = None, *, timeout: float | None = None
    ) -> LinearClient:
        """A client that acts as ``connection``: a person's sign-in, or by default the
        service's own card, with its pasted key or its installed app. ``timeout`` replaces
        the client's own timeouts."""
        row = connection.row if connection else await cls.get()
        if row.account_id:
            authorization = f"Bearer {await connection.get_access_token()}"
        elif "api_key" in row.secrets:
            authorization = row.secrets["api_key"]
        else:
            authorization = f"Bearer {await cls.get_access_token()}"
        client = httpx.AsyncClient(timeout=timeout) if timeout else None
        return LinearClient(authorization=authorization, client=client)

    @classmethod
    async def get_facts(cls, connection: Connection) -> dict[str, str | list[str]]:
        """The workspace, and each team by its key with its workflow states in Linear's
        order."""
        client = await cls.get_client(connection, timeout=_FACTS_TIMEOUT)
        try:
            workspace = await client.get_workspace_name()
            teams = await client.list_teams()
            workflow_states = await client.list_team_states()
        finally:
            await client.aclose()
        states = {}
        for state in sorted(workflow_states, key=lambda state: state["position"]):
            states.setdefault(state["team"]["key"], []).append(state["name"])
        facts = {"workspace": workspace}
        for team in sorted(teams, key=lambda team: team["key"]):
            # The key comes first, so that the cap of a line never cuts it.
            facts[f"{team['key']} ({team['name']}) states"] = states.get(team["key"], [])
        return facts

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict[str, Any]:
        facts = {}
        if settings.api_key:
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
            except Exception as error:  # noqa: BLE001 — any auth/transport failure is a rejected paste
                logger.warning("Linear service-identity connect rejected: %s", type(error).__name__)
                raise ServiceConnectError("Linear did not accept this API key.") from error
        return facts
