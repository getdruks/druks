from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import ApifyError


class ApifyClient(ServiceClient):
    """Apify's API, as one API token. Each call sends Apify's JSON as it is, and returns
    Apify's answer: a run, or a page of the items of a dataset."""

    name = "Apify"
    error = ApifyError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()["error"]
        return f"{error['type']}: {error['message']}"

    def get_error(self, response: httpx.Response, message: str) -> ApifyError:
        if response.status_code == 401:
            # A new token expires after 90 days, unless its creator picks another expiration.
            message += ". Paste the current API token on the Apify card."
        return ApifyError(message)

    async def request(self, method: str, path: str, **values) -> dict:
        """The ``data`` of Apify's answer, such as a run."""
        return (await self.send(method, path, **values)).json()["data"]

    async def start_run(self, actor_id: str, run_input: dict, params: dict | None = None) -> dict:
        """Start a run of the Actor ``actor_id`` with ``run_input``, and return the run at once:
        ``POST /v2/actors/{actor_id}/runs``. ``actor_id`` is the id of the Actor, or its name,
        such as ``apify/hello-world``. ``params`` are Apify's query parameters, such as
        ``{"build": "latest", "timeout": 300}``. A start that runs again starts a second run."""
        # Apify takes the name of an Actor in a path as username~actor-name.
        path = f"/v2/actors/{quote(actor_id.replace('/', '~'), safe='')}/runs"
        return await self.request("POST", path, params=params, json=run_input)

    async def get_run(self, run_id: str) -> dict:
        """``GET /v2/actor-runs/{run_id}``"""
        return await self.request("GET", f"/v2/actor-runs/{quote(run_id, safe='')}")

    async def abort_run(self, run_id: str) -> dict:
        """``POST /v2/actor-runs/{run_id}/abort``. Apify aborts only a run that is starting or
        running."""
        return await self.request("POST", f"/v2/actor-runs/{quote(run_id, safe='')}/abort")

    async def list_dataset_items(self, dataset_id: str, params: dict | None = None) -> dict:
        """One page of the items of the dataset ``dataset_id``, such as the ``defaultDatasetId``
        of a run: ``GET /v2/datasets/{dataset_id}/items``. ``params`` are Apify's query
        parameters, such as ``{"offset": 0, "limit": 100}``. The page holds Apify's ``items``,
        and the ``total`` of items in the dataset."""
        response = await self.send(
            "GET", f"/v2/datasets/{quote(dataset_id, safe='')}/items", params=params
        )
        # Apify answers with the items alone, and gives the size of the dataset in a header.
        return {
            "items": response.json(),
            "total": int(response.headers["X-Apify-Pagination-Total"]),
        }
