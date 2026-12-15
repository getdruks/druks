import base64
from itertools import count
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import WoocommerceError

# The WordPress REST API gives at most 100 items in one page of a list.
PAGE_SIZE = 100


class WoocommerceClient(ServiceClient):
    """WooCommerce's REST API v3 of one store, as the WordPress user of one REST API key. Each
    call returns WooCommerce's JSON as it is."""

    name = "WooCommerce"
    error = WoocommerceError

    def __init__(self, store_domain: str, consumer_key: str, consumer_secret: str) -> None:
        self.url = f"https://{store_domain}/wp-json/wc/v3"
        credentials = f"{consumer_key}:{consumer_secret}".encode()
        self.headers = {"Authorization": f"Basic {base64.b64encode(credentials).decode()}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        return f"{error['code']}: {error['message']}"

    async def list_items(self, path: str, params: dict | None = None) -> list[dict]:
        """The items of each page of the list at ``path`` that ``params``, WooCommerce's query
        parameters, find. The client sets ``per_page`` and ``page``, and asks for each page up
        to the number in ``X-WP-TotalPages``. It follows no address of the ``Link`` header, so
        it sends the key only to the store."""
        items = []
        for number in count(1):
            response = await self.send(
                "GET", path, params={**(params or {}), "per_page": PAGE_SIZE, "page": number}
            )
            items += response.json()
            if number >= int(response.headers["X-WP-TotalPages"]):
                return items

    async def list_orders(self, params: dict | None = None) -> list[dict]:
        """The orders that ``params`` find, such as ``{"status": "processing"}``, from each
        page: ``GET /wp-json/wc/v3/orders``."""
        return await self.list_items("/orders", params)

    async def get_order(self, order_id: int) -> dict:
        """``GET /wp-json/wc/v3/orders/{order_id}``"""
        return await self.request("GET", f"/orders/{quote(str(order_id), safe='')}")

    async def create_private_note(self, order_id: int, note: str) -> dict:
        """Add ``note`` to the order ``order_id`` as a private note, for the staff of the store:
        ``POST /wp-json/wc/v3/orders/{order_id}/notes``. The call sends ``customer_note`` false,
        so WooCommerce does not show the note to the customer or notify them. WooCommerce takes
        no idempotency key, so a call that runs again adds the note again."""
        return await self.request(
            "POST",
            f"/orders/{quote(str(order_id), safe='')}/notes",
            json={"note": note, "customer_note": False},
        )

    async def list_products(self, params: dict | None = None) -> list[dict]:
        """The products that ``params`` find, such as ``{"sku": "WOO-HOODIE"}``, from each page:
        ``GET /wp-json/wc/v3/products``."""
        return await self.list_items("/products", params)

    async def get_product(self, product_id: int) -> dict:
        """``GET /wp-json/wc/v3/products/{product_id}``"""
        return await self.request("GET", f"/products/{quote(str(product_id), safe='')}")

    async def update_product(self, product_id: int, fields: dict) -> dict:
        """Change the product ``product_id``: ``PUT /wp-json/wc/v3/products/{product_id}``.
        ``fields`` are WooCommerce's product properties, such as
        ``{"description": "<p>Organic cotton.</p>", "manage_stock": True, "stock_quantity": 12}``.
        The answer is the product as WooCommerce saved it. A call that runs again sets the same
        values again."""
        path = f"/products/{quote(str(product_id), safe='')}"
        return await self.request("PUT", path, json=fields)

    async def list_variations(self, product_id: int, params: dict | None = None) -> list[dict]:
        """The variations of the variable product ``product_id`` that ``params`` find, from each
        page: ``GET /wp-json/wc/v3/products/{product_id}/variations``."""
        path = f"/products/{quote(str(product_id), safe='')}/variations"
        return await self.list_items(path, params)

    async def update_variation(self, product_id: int, variation_id: int, fields: dict) -> dict:
        """Change the variation ``variation_id`` of the product ``product_id``:
        ``PUT /wp-json/wc/v3/products/{product_id}/variations/{variation_id}``. ``fields`` are
        WooCommerce's variation properties, such as ``{"stock_quantity": 4}``. A call that runs
        again sets the same values again."""
        path = (
            f"/products/{quote(str(product_id), safe='')}"
            f"/variations/{quote(str(variation_id), safe='')}"
        )
        return await self.request("PUT", path, json=fields)
