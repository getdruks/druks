import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import ExaClient
from .exceptions import ExaError

logger = logging.getLogger(__name__)


class Exa(Service):
    """The installation's Exa API key. It reaches each endpoint of the Exa API, and each of
    its requests spends the credits of its team."""

    description = (
        "An API key of your Exa team. Create a key for Druks on the "
        "[API Keys](https://dashboard.exa.ai/api-keys) page of the Exa dashboard, and paste "
        "it here. Exa gives a key no permissions: the key reaches each endpoint of the Exa "
        "API, and spends the credits of the team up to the rate limits and the budgets of "
        "the key and the team."
    )
    host = "api.exa.ai"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The name of the team of the key, from ``GET /websets/v0/teams/me``."""
        client = ExaClient(cls.host, settings.api_key.get_secret_value())
        try:
            team = await client.request("GET", "/websets/v0/teams/me")
        except ExaError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API key.
            logger.warning("Druks could not reach Exa: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Exa. Try again.") from error
        return {"team_name": team["name"]}

    @classmethod
    async def get_client(cls) -> ExaClient:
        """The Exa calls of the API key that the card holds."""
        return ExaClient(cls.host, (await cls.get()).secrets["api_key"])
