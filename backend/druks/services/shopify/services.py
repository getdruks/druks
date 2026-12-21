import logging
import re

import httpx
from pydantic import BaseModel, Field, field_validator

from druks.services import OauthExchangeError, Service, auth

from .client import ShopifyClient
from .exceptions import ShopifyError

logger = logging.getLogger(__name__)


class Shopify(Service):
    """The installation's Shopify store. Its grant acts as the app that a staff member of the
    store installed, with Shopify's scopes read_products, write_products and read_orders."""

    description = (
        "An app of your store, made in Shopify's Dev Dashboard. In the Shopify admin, open "
        "Settings, then Apps, then Develop apps, and build an app in the Dev Dashboard. In a "
        "version of the app, add the address of this dashboard, then /api/oauth/callback, to "
        "Allowed redirection URL(s), and give it the scopes read_products, write_products and "
        "read_orders. Release the version. Paste the first part of the myshopify.com address "
        "of the store, and the Client ID and the Client secret of the app here. Then click "
        "Install, and install the app as a staff member of the store. Shopify no longer gives "
        "a new app an access token that does not expire, so the card takes none."
    )
    host = "{shop}.myshopify.com"
    reads_outside_content = True
    required = False

    class Settings(BaseModel):
        shop: str = Field(
            title="Shop",
            description="Such as acme, the first part of acme.myshopify.com.",
        )

        @field_validator("shop")
        @classmethod
        def check_shop(cls, shop: str) -> str:
            # Each call sends the access token to this host, so the value is one name with no
            # dot, slash or port.
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", shop):
                raise ValueError(
                    "The shop must be only the first part of the myshopify.com address of your "
                    "store, such as acme in acme.myshopify.com."
                )
            return shop

    class Authentication(auth.Authentication):
        oauth = auth.Oauth(
            authorization_endpoint="https://{shop}.myshopify.com/admin/oauth/authorize",
            token_endpoint="https://{shop}.myshopify.com/admin/oauth/access_token",
            # Shopify joins scopes with commas. With expiring=1, the code exchange gives an
            # access token for one hour and a refresh token, which each new app must use.
            install_params={"scope": "read_products,write_products,read_orders", "expiring": "1"},
            header="x-shopify-access-token",
        )

        @classmethod
        async def get_install_endpoint(cls) -> str:
            """The page of the store where a staff member installs the app."""
            return cls.oauth.authorization_endpoint.format(**(await cls.service.get()).identity)

        @classmethod
        async def complete_install(cls, tokens: dict) -> None:
            """Keep the name of the store, from the ``shop`` query."""
            row = await cls.service.get()
            client = ShopifyClient(row.identity["shop"], tokens["access_token"])
            try:
                shop = (await client.query("{ shop { name } }"))["shop"]
            except ShopifyError as error:
                raise OauthExchangeError(cls.service.slug, str(error), context={}) from error
            except httpx.HTTPError as error:
                # The message of a transport error can quote a header, and so the access token.
                logger.warning("Druks could not reach Shopify: %s", type(error).__name__)
                raise OauthExchangeError(
                    cls.service.slug, "Druks could not reach Shopify", context={}
                ) from error
            row.identity = {**row.identity, "shop_name": shop["name"]}

        @classmethod
        def is_grant_revoked(cls, response: httpx.Response) -> bool:
            # Shopify gives this one answer to each refresh token that it no longer takes: an
            # expired one, a replaced one, and the one of an app that the store uninstalled.
            return response.status_code == 401 and response.json().get("error") == "invalid_request"

    @classmethod
    async def get_client(cls) -> ShopifyClient:
        """The Shopify calls of the app that the store installed."""
        row = await cls.get()
        return ShopifyClient(row.identity["shop"], await cls.get_access_token())
