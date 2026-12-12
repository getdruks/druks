import logging
import re

import httpx
from pydantic import BaseModel, Field, field_validator

from druks.services import Service, ServiceConnectError, auth

from .client import SupabaseClient
from .exceptions import SupabaseError

logger = logging.getLogger(__name__)


class Supabase(Service):
    """The installation's Supabase project. Its secret key acts as the service_role of the
    project, which bypasses Row Level Security."""

    # No host: the secret key bypasses Row Level Security, so no box holds it.
    description = (
        "A Supabase project. In the [Supabase dashboard](https://supabase.com/dashboard), "
        "open the project, then Settings → API Keys, and create a secret key for Druks. Paste "
        "the Project URL from the Connect dialog of the project, and the secret key as the API "
        "key here. The publishable key does not work. The secret key bypasses Row Level "
        "Security: it reads and changes each table that the Data API exposes, each object in "
        "Storage, and the users of the project. Druks keeps it on the app server, and no "
        "sandbox gets it."
    )
    required = False

    class Settings(BaseModel):
        url: str = Field(
            title="Project URL",
            description="Such as https://abcdefghijklmnopqrst.supabase.co, with no path.",
        )

        @field_validator("url")
        @classmethod
        def _https_origin(cls, url: str) -> str:
            # Each call sends the secret key to this address, so it holds a host and no path,
            # no query and no user.
            url = url.strip().removesuffix("/")
            if not re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]+)?", url):
                raise ValueError(
                    "The Project URL must be https:// and the host of the project, with no path."
                )
            return url

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Check the key with ``GET /rest/v1/``, the root of the Data API. Supabase answers it
        only for a secret key."""
        client = SupabaseClient(settings.url, settings.api_key.get_secret_value())
        try:
            await client.send("GET", "/rest/v1/")
        except SupabaseError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the secret key.
            logger.warning("Druks could not reach Supabase: %s", type(error).__name__)
            raise ServiceConnectError(
                "Druks could not reach the Supabase project. Check the Project URL, and try again."
            ) from error
        return {}

    @classmethod
    async def get_client(cls) -> SupabaseClient:
        """The Data API and Storage calls of the project, with the secret key of the card."""
        card = await cls.get()
        return SupabaseClient(card.identity["url"], card.secrets["api_key"])
