import base64
import re

from pydantic import BaseModel, Field, field_validator

from druks.secrets.models import VaultSecret
from druks.services import Service, auth

from .client import WoocommerceClient


class Woocommerce(Service):
    """The installation's WooCommerce store. Its REST API key acts as one WordPress user of the
    store, with the access of the key and the roles and capabilities of the user."""

    title = "WooCommerce"
    description = (
        "A REST API key of your WooCommerce store. The API key is the consumer secret of the "
        "REST API key. In WordPress, open WooCommerce > Settings > Advanced > REST API, and add "
        "a key. Select the WordPress user that your apps act as: the key acts with the roles and "
        "capabilities of the user. Give the key Read/Write access, or Read access when your apps "
        "only read. Copy the consumer secret before you leave the page, because WooCommerce "
        "hides it afterward. Druks reads one order to check the key. Paste the consumer key "
        "here, and the consumer secret as the API key."
    )
    host = "{store_domain}"
    reads_outside_content = True
    required = False

    class Settings(BaseModel):
        store_domain: str = Field(
            title="Store domain",
            description="The domain of your WordPress site, such as shop.example.com.",
        )
        consumer_key: str = Field(
            title="Consumer key", description="The consumer key of the REST API key."
        )

        @field_validator("store_domain")
        @classmethod
        def _host_name(cls, store_domain: str) -> str:
            # Each call goes to https://<store_domain>/wp-json/wc/v3, and a box sends the key
            # only to this host, so the value is a host name with no scheme, path or port.
            if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", store_domain):
                raise ValueError(
                    "The store domain must be a host name, such as shop.example.com, with no "
                    "https://, path or port."
                )
            return store_domain

    class Authentication(auth.Authentication):
        api_key = auth.ApiKey()

        @classmethod
        def get_authorization(cls, login: VaultSecret) -> str:
            credentials = f"{login.identity['consumer_key']}:{login.secrets['api_key']}"
            return f"Basic {base64.b64encode(credentials.encode()).decode()}"

    @classmethod
    async def verify(cls, settings: BaseModel) -> dict:
        """Read one order with ``GET /wp-json/wc/v3/orders``. The key needs read access, and its
        user must be able to read orders."""
        client = WoocommerceClient(
            settings.store_domain, settings.consumer_key, settings.api_key.get_secret_value()
        )
        with client.connecting():
            await client.request("GET", "/orders", params={"per_page": 1})
        return {}

    @classmethod
    async def get_client(cls) -> WoocommerceClient:
        """The WooCommerce calls of the REST API key that the card holds, in its store."""
        card = await cls.get()
        return WoocommerceClient(
            card.identity["store_domain"], card.identity["consumer_key"], card.secrets["api_key"]
        )
