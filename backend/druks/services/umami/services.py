import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from pydantic import BaseModel, Field, SecretStr, field_validator

from druks.services import Resource, ResourceError, Service
from druks.services.exceptions import ServiceConnectError, ServiceStoppedError

from .client import UmamiClient
from .exceptions import UmamiError

# A website id is uuid5(WEBSITE_NAMESPACE, resource name): the same name always gives
# the same id, so the site stores none. Any fixed UUID does; a new one orphans every website.
WEBSITE_NAMESPACE = uuid.UUID("685da713-6e91-4c55-bec7-258bcd4012c2")


class Umami(Service):
    """The installation's Umami. Connecting checks that the key can list its user's websites."""

    slug = "umami"
    description = "Tracks visits to the sites that you build."
    docs = "https://docs.druks.ai/services/umami#connect-an-umami-instance"
    required = False

    class Settings(BaseModel):
        url: str = Field(
            title="URL",
            description=(
                "The public https address of an Umami 3.4 or later, such as "
                "https://umami.example.com. Druks calls its API, and every visitor's browser "
                "loads its script."
            ),
        )
        api_key: SecretStr = Field(
            title="API key",
            description=(
                "A key from that instance's user. It can list that user's websites. "
                "Umami Cloud offers no API keys."
            ),
        )

        @field_validator("url")
        @classmethod
        def _public_https(cls, url: str) -> str:
            # druks.toml skips verify, so the slash that would load url//script.js goes here.
            url = url.strip().rstrip("/")
            if not url.startswith("https://"):
                raise ValueError("The Umami URL must start with https://.")
            return url

    @classmethod
    async def verify(cls, settings: Settings) -> dict[str, str]:
        client = UmamiClient(settings.url, settings.api_key.get_secret_value())
        try:
            await client.request("GET", "/api/websites", params={"pageSize": 1})
        except UmamiError as error:
            if error.status_code == 401:
                raise ServiceStoppedError("Umami did not accept this API key.") from error
            raise ServiceConnectError("Umami did not accept this API key.") from error
        except httpx.HTTPError as error:
            raise ServiceConnectError("Druks could not reach this Umami instance.") from error
        return {}

    @classmethod
    async def get_client(cls) -> UmamiClient:
        card = await cls.get()
        return UmamiClient(card.identity["url"], card.secrets["api_key"])

    class Websites(Resource):
        """One Umami website per site."""

        @property
        def website_id(self) -> str:
            return str(uuid.uuid5(WEBSITE_NAMESPACE, self.name))

        async def create(self, *, domain: str) -> None:
            client = await self.service.get_client()
            async with self._in_step("create"):
                try:
                    # A user's key gets 401 for a website that does not exist, and an
                    # admin's key gets 200 with null. Only a body is a website.
                    if await client.get_website(self.website_id):
                        return
                except UmamiError as error:
                    if error.status_code != 401:
                        raise
                await client.create_website(
                    {"id": self.website_id, "name": self.name, "domain": domain}
                )

        async def update(self, *, domain: str) -> None:
            client = await self.service.get_client()
            async with self._in_step("update"):
                await client.update_website(self.website_id, {"domain": domain})

        async def delete(self) -> None:
            client = await self.service.get_client()
            async with self._in_step("delete"):
                try:
                    await client.delete_website(self.website_id)
                except UmamiError as error:
                    # A user's key gets 401 for a website that does not exist.
                    if error.status_code not in (401, 404):
                        raise

        @asynccontextmanager
        async def _in_step(self, step: str) -> AsyncIterator[None]:
            try:
                yield
            except UmamiError as error:
                raise ResourceError(
                    step, self.path, f"Umami refused the website ({error.status_code})."
                ) from error
