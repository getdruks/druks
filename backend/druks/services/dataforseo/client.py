import base64

import httpx

from druks.services.client import ServiceClient

from .exceptions import DataforseoError

# DataForSEO's status code of an answer or a task that it did, and of a task whose search
# found nothing.
OK = 20000
NO_SEARCH_RESULTS = 40102


class DataforseoClient(ServiceClient):
    """DataForSEO's API, as the API login and API password of one account. A call sends
    DataForSEO one task, and returns DataForSEO's task as it is: its ``id``, its ``cost`` in USD,
    and its ``result``. DataForSEO charges for each call. A call that runs again asks again, and
    DataForSEO charges for it again."""

    name = "DataForSEO"
    error = DataforseoError

    def __init__(self, host: str, login: str, api_key: str) -> None:
        credentials = base64.b64encode(f"{login}:{api_key}".encode()).decode()
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Basic {credentials}"}

    def get_error_message(self, response: httpx.Response) -> str:
        answer = response.json()
        return f"{answer['status_code']}: {answer['status_message']}"

    async def request(self, method: str, path: str, **values) -> dict:
        """The one task of DataForSEO's answer to one request. DataForSEO answers most refusals
        with HTTP 200, and gives the reason in the status code of the answer or of its task."""
        response = await self.send(method, path, **values)
        answer = response.json()
        answered = (
            f"{self.name} answered {method} {self.url}{path} with HTTP {response.status_code}"
        )
        if answer["status_code"] != OK:
            raise self.error(f"{answered}: {answer['status_code']}: {answer['status_message']}")
        [task] = answer["tasks"]
        if task["status_code"] not in (OK, NO_SEARCH_RESULTS):
            raise self.error(
                f"{answered}: {task['status_code']}: {task['status_message']} "
                f"(task ID {task['id']})"
            )
        return task

    async def get_google_organic_serp(
        self, keyword: str, *, location_code: int, language_code: str, depth: int, **fields
    ) -> dict:
        """The task of Google's search results for ``keyword``, from
        ``POST /v3/serp/google/organic/live/advanced``. ``depth`` is the number of results, and
        DataForSEO can charge more for a greater depth. ``fields`` are DataForSEO's other fields
        of the task, such as ``tag="weekly-report"``."""
        task = {
            "keyword": keyword,
            "location_code": location_code,
            "language_code": language_code,
            "depth": depth,
            **fields,
        }
        return await self.request("POST", "/v3/serp/google/organic/live/advanced", json=[task])

    async def get_google_ads_search_volume(
        self, keywords: list[str], *, location_code: int, language_code: str, **fields
    ) -> dict:
        """The task of the Google Ads search volume of ``keywords``, from
        ``POST /v3/keywords_data/google_ads/search_volume/live``. ``fields`` are DataForSEO's
        other fields of the task, as for ``get_google_organic_serp``."""
        task = {
            "keywords": keywords,
            "location_code": location_code,
            "language_code": language_code,
            **fields,
        }
        return await self.request(
            "POST", "/v3/keywords_data/google_ads/search_volume/live", json=[task]
        )
