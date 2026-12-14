import base64
import re
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import CloudinaryError


class CloudinaryClient(ServiceClient):
    """Cloudinary's Upload API and Admin API, as one API key of a product environment. Each call
    returns Cloudinary's answer as it is, such as an asset with its ``asset_id``, ``public_id``,
    ``resource_type``, ``version``, ``format`` and ``secure_url``."""

    name = "Cloudinary"
    error = CloudinaryError

    def __init__(self, host: str, cloud_name: str, api_key: str, api_secret: str) -> None:
        self.url = f"https://{host}/v1_1/{quote(cloud_name, safe='')}"
        credentials = base64.b64encode(f"{api_key}:{api_secret}".encode()).decode()
        self.headers = {"Authorization": f"Basic {credentials}"}

    def get_error_message(self, response: httpx.Response) -> str:
        return response.json()["error"]["message"]

    async def upload_file(
        self, content: bytes, resource_type: str = "image", params: dict | None = None
    ) -> dict:
        """Upload the bytes ``content`` as an asset: ``POST /<resource_type>/upload``.
        ``resource_type`` names Cloudinary's resource type, such as ``video`` or ``auto``.
        ``params`` are Cloudinary's upload parameters, such as ``{"public_id": "products/mug"}``.
        An upload that runs again uploads the file again."""
        path = f"/{quote(resource_type, safe='')}/upload"
        return await self.request("POST", path, data=params, files={"file": content})

    async def upload_url(
        self, url: str, resource_type: str = "image", params: dict | None = None
    ) -> dict:
        """Upload the file that Cloudinary fetches from ``url`` as an asset, as ``upload_file``
        does."""
        path = f"/{quote(resource_type, safe='')}/upload"
        return await self.request("POST", path, data={**(params or {}), "file": url})

    async def get_asset(self, asset_id: str) -> dict:
        """The asset ``asset_id``: ``GET /resources/<asset_id>``."""
        return await self.request("GET", f"/resources/{quote(asset_id, safe='')}")

    async def delete_asset(self, asset_id: str) -> dict:
        """Delete the asset ``asset_id``: ``DELETE /resources``. A delete that runs again sends
        the delete again."""
        return await self.request("DELETE", "/resources", data={"asset_ids[]": [asset_id]})

    @staticmethod
    def get_delivery_url(asset: dict, transformation: str) -> str:
        """The URL that delivers ``asset``, an answer of ``upload_file``, ``upload_url`` or
        ``get_asset``, with ``transformation`` as Cloudinary writes it in a URL, such as
        ``c_scale,w_300``, or a chain such as ``c_crop,w_400/c_scale,w_200``. It sends no
        request. It refuses a transformation with an empty part, a dot segment, ``?``, ``#``,
        a backslash or a space, each of which would cut the asset out of the path, and an
        asset whose URL has no version."""
        parts = set(transformation.split("/"))
        if re.search(r"[?#\\\s]", transformation) or parts & {"", ".", ".."}:
            raise ValueError(f"{transformation!r} is not a transformation of a Cloudinary URL.")
        # Cloudinary reads the transformations from the part of the path before the version.
        version = f"/v{asset['version']}/"
        if version not in asset["secure_url"]:
            raise ValueError(f"The URL {asset['secure_url']} has no version {version}.")
        prefix, _, public_id = asset["secure_url"].partition(version)
        return f"{prefix}/{transformation}{version}{public_id}"
