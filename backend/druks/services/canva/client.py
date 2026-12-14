from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import CanvaError

# The most designs that Canva gives in one page.
DESIGNS_PAGE_SIZE = 100


class CanvaClient(ServiceClient):
    """Canva's REST APIs, as the Canva user of one sign-in. Each call sends Canva's JSON as it
    is, and returns the design or the export job of Canva's answer. A list returns the designs
    of each page, in order."""

    name = "Canva"
    error = CanvaError

    def __init__(self, access_token: str) -> None:
        self.url = "https://api.canva.com/rest/v1"
        self.headers = {"Authorization": f"Bearer {access_token}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        return f"{error['code']}: {error['message']}"

    async def list_designs(self, **params) -> list[dict]:
        """The designs that Canva lists for ``params``, its query parameters, such as
        ``query="report"`` or ``ownership="owned"``: ``GET /v1/designs``. The client asks
        ``api.canva.com`` for the page after each ``continuation`` of an answer."""
        params = {**params, "limit": DESIGNS_PAGE_SIZE}
        page = await self.request("GET", "/designs", params=params)
        designs = page["items"]
        while page.get("continuation"):
            cursor = {"continuation": page["continuation"]}
            page = await self.request("GET", "/designs", params={**params, **cursor})
            designs += page["items"]
        return designs

    async def get_design(self, design_id: str) -> dict:
        """The design ``design_id``, with the ``urls`` of its editor and its view:
        ``GET /v1/designs/{designId}``."""
        return (await self.request("GET", f"/designs/{quote(design_id, safe='')}"))["design"]

    async def create_design(self, body: dict) -> dict:
        """Create the design of ``body``, and return it with the ``urls`` of its editor and its
        view: ``POST /v1/designs``. ``body`` names a ``design_type``, a preset such as
        ``{"type": "preset", "name": "presentation"}`` or a custom size, and can name a
        ``title``. Canva documents no idempotency key, so a create that runs again creates
        another design."""
        return (await self.request("POST", "/designs", json=body))["design"]

    async def create_export_job(self, design_id: str, format: dict) -> dict:
        """Start an export of the design ``design_id`` in ``format``, and return the job:
        ``POST /v1/exports``. ``format`` is Canva's export format with the pages to export,
        such as ``{"type": "pdf", "pages": [1, 2]}``. Canva documents no idempotency key, so
        an export that runs again starts another job."""
        body = {"design_id": design_id, "format": format}
        return (await self.request("POST", "/exports", json=body))["job"]

    async def get_export_job(self, export_id: str) -> dict:
        """The export job ``export_id``: ``GET /v1/exports/{exportId}``. Its ``status`` is
        ``in_progress`` until Canva finishes the export, then ``success``, and its ``urls``
        hold the download URLs in the order of the pages. A job that Canva could not finish
        raises CanvaError with the code and the message of Canva."""
        job = (await self.request("GET", f"/exports/{quote(export_id, safe='')}"))["job"]
        if job["status"] == "failed":
            error = job["error"]
            raise CanvaError(
                f"Canva could not finish the export job {export_id}: "
                f"{error['code']}: {error['message']}"
            )
        return job
