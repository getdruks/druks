import logging

import httpx
from pydantic import BaseModel

from druks.services import Service, ServiceConnectError, auth

from .client import OBJECTS, HubspotClient
from .exceptions import HubspotError

logger = logging.getLogger(__name__)


class Hubspot(Service):
    """The installation's HubSpot connection. Its service key reaches each record of each
    object that its scopes name, in the whole HubSpot account."""

    title = "HubSpot"
    description = (
        "A service key of your HubSpot account. A super admin, or a user with the Developer "
        "tools access permission, creates it in HubSpot under Development, then Keys, then "
        "Service keys. Add the scopes crm.objects.contacts.read, which Druks needs to check "
        "the key, and crm.objects.companies.read. Add crm.objects.deals.read and "
        "crm.objects.deals.write only when an app makes or changes deals. Paste the key as "
        "the API key here. The access token of a legacy private app with the same scopes "
        "works too."
    )
    host = "api.hubapi.com"
    required = False

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the pasted key with a read of one contact, which needs
        crm.objects.contacts.read: ``GET /crm/objects/2026-09/contacts``."""
        client = HubspotClient(cls.host, settings.api_key.get_secret_value())
        try:
            await client.request("GET", f"{OBJECTS}/contacts", params={"limit": 1})
        except HubspotError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the service key.
            logger.warning("Druks could not reach HubSpot: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach HubSpot. Try again.") from error
        return {}

    @classmethod
    async def get_client(cls) -> HubspotClient:
        """The HubSpot calls of the service key that the card holds."""
        return HubspotClient(cls.host, (await cls.get()).secrets["api_key"])
