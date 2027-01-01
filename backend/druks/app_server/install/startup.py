"""The one call of the app server to web, at its start."""

import asyncio
import time

import httpx

from druks.app_server import constants
from druks.app_server.exceptions import SecretsRefusedError

# drukbox waits 60 seconds for a new app server, and then says only that the app server is not
# ready. An app server that stops first gives its reason.
GIVE_UP_SECONDS = 30
TRY_SECONDS = 5


async def fetch_secrets(token: str) -> dict[str, str]:
    """The secrets of the app server that holds ``token``, by the names of its settings."""
    deadline = time.monotonic() + GIVE_UP_SECONDS
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as client:
        while True:
            try:
                async with asyncio.timeout(TRY_SECONDS):
                    answer = await client.get(constants.SECRETS_URL)
            except (httpx.TransportError, TimeoutError) as error:
                failure = f"The app server cannot reach web for its secrets: {error!r}."
            else:
                if answer.is_success:
                    return answer.json()
                failure = f"web gave the app server no secrets. It answered {answer.status_code}."
                if answer.status_code == 409:
                    failure = f"{failure} {answer.json()['detail']}"
                if not answer.is_server_error:
                    raise SecretsRefusedError(failure)
            if time.monotonic() > deadline:
                raise SecretsRefusedError(failure)
            await asyncio.sleep(1)
