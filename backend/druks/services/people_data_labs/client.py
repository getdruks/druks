import httpx

from druks.services.client import ServiceClient

from .exceptions import PeopleDataLabsError


class PeopleDataLabsClient(ServiceClient):
    """People Data Labs' API, version 5, as one API key. Each call finds one record, sends
    People Data Labs' parameters as they are, and returns People Data Labs' answer, with its
    ``likelihood``. A field that People Data Labs has no data for is null."""

    name = "People Data Labs"
    error = PeopleDataLabsError

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}/v5"
        self.headers = {"X-Api-Key": api_key}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()["error"]
        return f"{error['type']}: {error['message']}"

    def get_error(self, response: httpx.Response, message: str) -> PeopleDataLabsError:
        return PeopleDataLabsError(message, status_code=response.status_code)

    async def enrich_person(self, params: dict, *, min_likelihood: int) -> dict:
        """The one person that the match inputs of ``params`` find, such as ``email``, or
        ``name`` and ``company``, with a ``likelihood`` of ``min_likelihood`` or more:
        ``GET /v5/person/enrich``. ``params`` also holds People Data Labs' other parameters,
        such as ``required`` and ``data_include``. The answer holds the person in ``data``.
        When People Data Labs finds no such person, it answers HTTP 404, and the call raises.
        Each match spends one credit, so a call that runs again spends a credit again."""
        return await self.request(
            "GET", "/person/enrich", params={**params, "min_likelihood": min_likelihood}
        )

    async def enrich_company(self, params: dict, *, min_likelihood: int) -> dict:
        """The one company that the match inputs of ``params`` find, such as ``website``, or
        ``name`` and ``country``, with a ``likelihood`` of ``min_likelihood`` or more:
        ``GET /v5/company/enrich``. ``params`` also holds People Data Labs' other parameters,
        such as ``required`` and ``data_include``. The answer holds the fields of the company
        at its top, beside ``likelihood``, and not in ``data``. When People Data Labs finds no
        such company, it answers HTTP 404, and the call raises. Each match spends one credit,
        so a call that runs again spends a credit again."""
        return await self.request(
            "GET", "/company/enrich", params={**params, "min_likelihood": min_likelihood}
        )
