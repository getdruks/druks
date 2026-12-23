from pydantic import BaseModel

from druks.services import Service, auth

from .client import OBJECTS, HubspotClient


class Hubspot(Service):
    """The installation's HubSpot connection. Its service key reaches each record of each
    object that its scopes name, in the whole HubSpot account."""

    title = "HubSpot"
    description = "Reads contacts and companies in HubSpot, and creates and updates deals."
    docs = "https://docs.druks.ai/services/hubspot#connect-a-service-key"
    host = "api.hubapi.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the pasted key with a read of one contact, which needs
        crm.objects.contacts.read: ``GET /crm/objects/2026-09/contacts``."""
        client = HubspotClient(cls.host, settings.api_key.get_secret_value())
        with client.connecting():
            await client.request("GET", f"{OBJECTS}/contacts", params={"limit": 1})
        return {}

    @classmethod
    async def get_client(cls) -> HubspotClient:
        """The HubSpot calls of the service key that the card holds."""
        return HubspotClient(cls.host, (await cls.get()).secrets["api_key"])
