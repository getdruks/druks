import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import ApifyClient
from .exceptions import ApifyError

logger = logging.getLogger(__name__)


class Apify(Service):
    """The installation's Apify account. Its API token runs each Actor and reads each dataset
    that the permissions of the token reach."""

    description = (
        "An API token of your Apify account. In Apify Console, open [Settings > API & "
        "Integrations](https://console.apify.com/settings/integrations), and select Create a "
        "new token. Apify sets an expiration of 90 days by default. In Expiration, choose No "
        "expiration, or paste a new token here before the old one expires. Turn on Limit "
        "token permissions. Under Resource-specific permissions, add each Actor that your "
        "apps run, with the Run permission. Add the account-level Run permission on Actors "
        "only when an app chooses its Actor as it runs. Turn on Allow this token to access "
        "default run storages, so that the token reads the dataset of each run that it "
        "starts. Under Running Actors, select Restricted access, so that each run reaches "
        "only what the token reaches. Paste the token as the API key here."
    )
    host = "api.apify.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The username of the account of the token, from ``GET /v2/users/me``."""
        client = ApifyClient(cls.host, settings.api_key.get_secret_value())
        try:
            user = await client.request("GET", "/v2/users/me")
        except ApifyError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the API token.
            logger.warning("Druks could not reach Apify: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach Apify. Try again.") from error
        # Apify tells a token with limited permissions less about its account.
        return {"username": user.get("username", "")}

    @classmethod
    async def get_client(cls) -> ApifyClient:
        """The Apify calls of the API token that the card holds."""
        return ApifyClient(cls.host, (await cls.get()).secrets["api_key"])
