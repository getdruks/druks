import uuid

import httpx
from pydantic import BaseModel, Field, SecretStr, field_validator

from druks.services import Resource, ResourceError, Service
from druks.services.exceptions import ServiceConnectError

# A website id is uuid5(WEBSITE_NAMESPACE, resource name): the same name always gives
# the same id, so the site stores none. Any fixed UUID does; a new one orphans every website.
WEBSITE_NAMESPACE = uuid.UUID("685da713-6e91-4c55-bec7-258bcd4012c2")


class Umami(Service):
    """The installation's Umami. Connecting checks that the key can list its user's websites."""

    slug = "umami"
    description = "The Umami instance for this installation's sites."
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
        try:
            async with cls._client(settings.url, settings.api_key.get_secret_value()) as client:
                response = await client.get("/api/websites", params={"pageSize": 1})
        except httpx.HTTPError as error:
            raise ServiceConnectError("Druks could not reach this Umami instance.") from error
        if response.status_code >= 400:
            raise ServiceConnectError("Umami did not accept this API key.")
        return {}

    @classmethod
    async def get_client(cls) -> httpx.AsyncClient:
        card = await cls.get()
        return cls._client(card.identity["url"], card.secrets["api_key"])

    @staticmethod
    def _client(url: str, api_key: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=url, headers={"Authorization": f"Bearer {api_key}"}, timeout=30
        )

    class Websites(Resource):
        """One Umami website per site."""

        @property
        def website_id(self) -> str:
            return str(uuid.uuid5(WEBSITE_NAMESPACE, self.name))

        async def create(self, *, domain: str) -> None:
            async with await self.service.get_client() as client:
                existing = await client.get(f"/api/websites/{self.website_id}")
                # A user's key gets 401 for a website that does not exist, and an
                # admin's key gets 200 with null. Only a body is a website.
                if existing.status_code == 200 and existing.json():
                    return
                created = await client.post(
                    "/api/websites",
                    json={"id": self.website_id, "name": self.name, "domain": domain},
                )
                await self._refuse("create", created)

        async def update(self, *, domain: str) -> None:
            async with await self.service.get_client() as client:
                updated = await client.post(
                    f"/api/websites/{self.website_id}", json={"domain": domain}
                )
                await self._refuse("update", updated)

        async def delete(self) -> None:
            async with await self.service.get_client() as client:
                removed = await client.delete(f"/api/websites/{self.website_id}")
                # A user's key gets 401 for a website that does not exist.
                if removed.status_code in (401, 404):
                    return
                await self._refuse("delete", removed)

        async def _refuse(self, step: str, response: httpx.Response) -> None:
            if response.status_code >= 400:
                raise ResourceError(
                    step, self.path, f"Umami refused the website ({response.status_code})."
                )
