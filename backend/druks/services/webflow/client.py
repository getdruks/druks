import json
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import WebflowError

# The most items that Webflow gives in one page of a list of items.
PAGE_SIZE = 100


class WebflowClient(ServiceClient):
    """Version 2 of Webflow's Data API, as one site token. Each call sends Webflow's JSON as it
    is, and returns Webflow's answer. A call names a site, a collection, an item and a locale by
    its id, and a field of an item by its slug."""

    name = "Webflow"
    error = WebflowError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/v2"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        message = f"{error['code']}: {error['message']}"
        # Webflow names each value that it refused in details, such as a field of fieldData.
        if details := error.get("details"):
            message += f" {json.dumps(details)}"
        return message

    async def list_sites(self) -> list[dict]:
        """The sites that the token reaches: ``GET /sites``. A site token reaches the one site
        that it was made for."""
        return (await self.request("GET", "/sites"))["sites"]

    async def get_site(self, site_id: str) -> dict:
        """The site ``site_id``, with the ``cmsLocaleId`` of each of its ``locales``:
        ``GET /sites/{site_id}``."""
        return await self.request("GET", f"/sites/{quote(site_id, safe='')}")

    async def list_collections(self, site_id: str) -> list[dict]:
        """The collections of the site ``site_id``, without their fields:
        ``GET /sites/{site_id}/collections``."""
        answer = await self.request("GET", f"/sites/{quote(site_id, safe='')}/collections")
        return answer["collections"]

    async def get_collection(self, collection_id: str) -> dict:
        """The collection ``collection_id``, with the ``slug``, the ``type`` and the
        ``validations`` of each of its ``fields``: ``GET /collections/{collection_id}``."""
        return await self.request("GET", f"/collections/{quote(collection_id, safe='')}")

    async def list_items(self, collection_id: str, params: dict | None = None) -> list[dict]:
        """The staged items of the collection ``collection_id``, in order:
        ``GET /collections/{collection_id}/items``. ``params`` are Webflow's query parameters,
        such as ``{"cmsLocaleId": cms_locale_id, "slug": "mostly-harmless"}``. The client reads
        pages of 100 items from the requested ``offset`` until it gets a shorter page."""
        path = f"/collections/{quote(collection_id, safe='')}/items"
        params = {**(params or {}), "limit": PAGE_SIZE}
        page = await self.request("GET", path, params=params)
        items = page["items"]
        while len(page["items"]) == PAGE_SIZE:
            offset = page["pagination"]["offset"] + PAGE_SIZE
            page = await self.request("GET", path, params={**params, "offset": offset})
            items += page["items"]
        return items

    async def get_item(self, collection_id: str, item_id: str, params: dict | None = None) -> dict:
        """The staged item ``item_id`` of the collection ``collection_id``:
        ``GET /collections/{collection_id}/items/{item_id}``. ``params`` are Webflow's query
        parameters, such as ``{"cmsLocaleId": cms_locale_id}`` for one locale of the item."""
        path = f"/collections/{quote(collection_id, safe='')}/items/{quote(item_id, safe='')}"
        return await self.request("GET", path, params=params)

    async def create_items(self, collection_id: str, body: dict) -> dict:
        """Make the staged items of ``body`` in the collection ``collection_id``, and return
        them: ``POST /collections/{collection_id}/items/insert``. Each entry of ``items`` holds
        its ``fieldData`` by field slug, and can hold ``cmsLocaleIds``, ``isDraft`` and
        ``isArchived``. Webflow makes each item a draft unless its entry sets ``isDraft`` to
        false, and publishes none. Webflow takes no idempotency key, so a create that runs
        again sends the items again."""
        path = f"/collections/{quote(collection_id, safe='')}/items/insert"
        return await self.request("POST", path, json=body)

    async def update_items(self, collection_id: str, body: dict) -> dict:
        """Change the staged items of ``body`` in the collection ``collection_id``, and return
        them: ``PATCH /collections/{collection_id}/items``. Each entry of ``items`` names its
        item by ``id``, and its locale by ``cmsLocaleId``. Without ``cmsLocaleId``, Webflow
        changes the item in the primary locale. The change stays staged, and the live site
        keeps the item as it was until the item is published."""
        path = f"/collections/{quote(collection_id, safe='')}/items"
        return await self.request("PATCH", path, json=body)

    async def publish_items(self, collection_id: str, body: dict) -> dict:
        """Publish the items of the collection ``collection_id`` that ``body`` names, and no
        other content of the site: ``POST /collections/{collection_id}/items/publish``.
        ``body`` names the items in ``itemIds``, or each item with its ``cmsLocaleIds`` in
        ``items``. Webflow answers with ``publishedItemIds``, and with ``errors`` for each item
        that it did not publish."""
        path = f"/collections/{quote(collection_id, safe='')}/items/publish"
        return await self.request("POST", path, json=body)
