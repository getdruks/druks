import logging

import httpx
from pydantic import BaseModel, Field, SecretStr

from druks.services import Service, ServiceConnectError, auth

from .client import WhatsappCloudClient
from .exceptions import WhatsappCloudError

logger = logging.getLogger(__name__)


class WhatsappCloud(Service):
    """The installation's business phone number on the WhatsApp Cloud API of Meta. Its access
    token sends from each phone number of each WhatsApp Business account of its system user."""

    title = "WhatsApp Cloud API"
    description = (
        "Meta's official WhatsApp Cloud API, for one business phone number. It is not the "
        "WhatsApp of Chat, which links a number through WAHA. In Meta's Business settings, add "
        "a system user, and assign it your Meta app and your WhatsApp Business account. "
        "Generate its token for the app with the permission whatsapp_business_messaging. Paste "
        "the token as the API key here, and the phone number ID from the API Setup page of the "
        "app. To receive messages and statuses, also paste the app secret and a verify token."
    )
    host = "graph.facebook.com"
    required = False

    class Settings(BaseModel):
        phone_number_id: str = Field(
            title="Phone number ID",
            description=(
                "The ID of the business phone number on the API Setup page of your Meta app. "
                "It is not the phone number."
            ),
        )
        app_secret: SecretStr = Field(
            default=SecretStr(""),
            title="App secret",
            description=(
                "The app secret in App settings → Basic of your Meta app. Druks checks the "
                "signature of each event with it. Leave it empty when Meta sends no events."
            ),
        )
        verify_token: SecretStr = Field(
            default=SecretStr(""),
            title="Verify token",
            description=(
                "A string of your choice. Give the same verify token to the callback URL "
                "/_external/whatsapp_cloud/events/ of Druks in Use cases → Customize → "
                "Configuration of your Meta app."
            ),
        )

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The display number and the verified name of the phone number, from
        ``GET /<phone-number-id>``."""
        client = WhatsappCloudClient(
            cls.host, settings.api_key.get_secret_value(), settings.phone_number_id
        )
        try:
            phone_number = await client.request(
                "GET", "", params={"fields": "display_phone_number,verified_name"}
            )
        except WhatsappCloudError as error:
            raise ServiceConnectError(str(error)) from error
        except httpx.HTTPError as error:
            # The message of a transport error can quote a header, and so the access token.
            logger.warning("Druks could not reach WhatsApp Cloud: %s", type(error).__name__)
            raise ServiceConnectError("Druks could not reach WhatsApp Cloud. Try again.") from error
        return {
            "display_phone_number": phone_number["display_phone_number"],
            "verified_name": phone_number["verified_name"],
        }

    @classmethod
    async def get_client(cls) -> WhatsappCloudClient:
        """The calls of the phone number of the card, with its access token."""
        row = await cls.get()
        return WhatsappCloudClient(
            cls.host, row.secrets["api_key"], row.identity["phone_number_id"]
        )
