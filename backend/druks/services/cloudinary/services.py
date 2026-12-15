import base64

from pydantic import BaseModel, Field, field_validator

from druks.secrets.models import VaultSecret
from druks.services import Service, auth

from .client import CloudinaryClient

# The hosts of Cloudinary's API. Cloudinary serves a product environment of its EU or AP data
# center at the host of that data center.
API_HOSTS = ("api.cloudinary.com", "api-eu.cloudinary.com", "api-ap.cloudinary.com")


class Cloudinary(Service):
    """The installation's Cloudinary API key and its secret. The key acts in its product
    environment with the permissions of its role."""

    description = (
        "An API key of a Cloudinary product environment, with its secret. In the Cloudinary "
        "Console, open Settings, then API Keys, and click Generate New API Key. The key acts "
        "with its role, and folder roles can limit it to some folders. Druks reads the usage of "
        "the product environment to check the key. Paste Cloudinary's API key as the Cloudinary "
        "API key, and its API secret as the API key here. Change the API host only when "
        "Cloudinary keeps the product environment in its EU or AP data center."
    )
    host = "{api_host}"
    required = False

    class Settings(BaseModel):
        cloud_name: str = Field(
            title="Cloud name", description="The cloud name of the product environment."
        )
        cloudinary_api_key: str = Field(
            title="Cloudinary API key",
            description=(
                "The API key that Cloudinary shows with the API secret. Paste the API secret as "
                "the API key."
            ),
        )
        api_host: str = Field(
            default="api.cloudinary.com",
            title="API host",
            description=(
                "api.cloudinary.com, unless Cloudinary keeps the product environment in its EU "
                "or AP data center. Then api-eu.cloudinary.com or api-ap.cloudinary.com."
            ),
        )

        @field_validator("api_host")
        @classmethod
        def _host_of_cloudinary(cls, api_host: str) -> str:
            # Each call sends the API secret to this host, so it is one of the hosts of Cloudinary.
            if api_host not in API_HOSTS:
                raise ValueError(f"The API host must be one of {', '.join(API_HOSTS)}.")
            return api_host

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login: VaultSecret) -> str:
            # Cloudinary takes its API key as the user of Basic auth, and the API secret, which
            # the card holds as the API key, as the password.
            credentials = f"{login.identity['cloudinary_api_key']}:{login.secrets['api_key']}"
            return f"Basic {base64.b64encode(credentials.encode()).decode()}"

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """The plan of the product environment, from ``GET /usage``."""
        client = CloudinaryClient(
            settings.api_host,
            settings.cloud_name,
            settings.cloudinary_api_key,
            settings.api_key.get_secret_value(),
        )
        with client.connecting():
            answer = await client.request("GET", "/usage")
        return {"plan": answer["plan"]}

    @classmethod
    async def get_client(cls) -> CloudinaryClient:
        """The Cloudinary calls of the API key that the card holds."""
        card = await cls.get()
        return CloudinaryClient(
            card.identity["api_host"],
            card.identity["cloud_name"],
            card.identity["cloudinary_api_key"],
            card.secrets["api_key"],
        )
