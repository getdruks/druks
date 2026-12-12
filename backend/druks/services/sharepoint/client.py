from urllib.parse import quote

from druks.services.microsoft import MicrosoftClient


def list_path(site_id: str, list_id: str) -> str:
    """The path of the list ``list_id`` of the site ``site_id``."""
    return f"/v1.0/sites/{quote(site_id, safe='')}/lists/{quote(list_id, safe='')}"


class SharepointClient(MicrosoftClient):
    """The list calls of Microsoft Graph on SharePoint sites, as the signed-in person. Each
    sends Graph's JSON as it is, and returns Graph's answer. Graph takes no idempotency key,
    so a create that runs again makes the item again."""

    async def get_site(self, hostname: str, path: str) -> dict:
        """The site at ``path`` on ``hostname``, such as ``/sites/marketing`` on
        ``contoso.sharepoint.com``. Its ``id`` names the site in each other call."""
        return await self.request("GET", f"/v1.0/sites/{quote(hostname, safe='')}:{quote(path)}")

    async def list_lists(self, site_id: str) -> dict:
        return await self.request("GET", f"/v1.0/sites/{quote(site_id, safe='')}/lists")

    async def list_items(self, site_id: str, list_id: str, params: dict | None = None) -> dict:
        """One page of the items of ``list_id``, each with its fields. ``params`` are Graph's
        query parameters, such as ``{"$top": 50}``. A ``$expand`` in them takes the place of
        ``fields``."""
        return await self.request(
            "GET",
            f"{list_path(site_id, list_id)}/items",
            params={"$expand": "fields", **(params or {})},
        )

    async def get_item(self, site_id: str, list_id: str, item_id: str) -> dict:
        path = f"{list_path(site_id, list_id)}/items/{quote(item_id, safe='')}"
        return await self.request("GET", path, params={"$expand": "fields"})

    async def create_item(self, site_id: str, list_id: str, body: dict) -> dict:
        return await self.request("POST", f"{list_path(site_id, list_id)}/items", json=body)

    async def update_item(
        self, site_id: str, list_id: str, item_id: str, body: dict, etag: str
    ) -> dict:
        """Change the fields of ``body`` on the item ``item_id``. Graph refuses the change
        with HTTP 412 when the ``eTag`` of the item is no longer ``etag``."""
        path = f"{list_path(site_id, list_id)}/items/{quote(item_id, safe='')}/fields"
        return await self.request("PATCH", path, json=body, headers={"If-Match": etag})
