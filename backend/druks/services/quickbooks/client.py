from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import QuickbooksError

# Intuit answers each request in minor version 75 at least, and 75 is its latest minor version.
# Each call names it, so an answer keeps its shape when Intuit adds a minor version.
MINOR_VERSION = 75
# The most entities that Intuit gives in the answer to one query.
PAGE_SIZE = 1000


class QuickbooksClient(ServiceClient):
    """The Accounting API of QuickBooks Online at one company, on ``api_host``, as the user of
    one sign-in. Each call sends Intuit's JSON as it is, and returns the entity of Intuit's
    answer. A list returns the entities of each page, in order."""

    name = "QuickBooks"
    error = QuickbooksError

    def __init__(self, api_host: str, realm_id: str, access_token: str) -> None:
        self.url = f"https://{api_host}/v3/company/{quote(realm_id, safe='')}"
        self.headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}

    def get_error_message(self, response: httpx.Response) -> str:
        errors = response.json()["Fault"]["Error"]
        # Intuit leaves the Detail out of some errors, such as a refused access token.
        return "; ".join(
            f"{error['Message']} (code {error['code']})"
            + (f": {error['Detail']}" if error.get("Detail") else "")
            for error in errors
        )

    async def request(self, method: str, path: str, **values) -> dict:
        """The JSON of Intuit's answer, in minor version 75. Intuit can answer a refusal with
        HTTP 200 and a ``Fault``, and such an answer raises QuickbooksError too."""
        params = {"minorversion": MINOR_VERSION, **values.pop("params", {})}
        response = await self.send(method, path, params=params, **values)
        answer = response.json()
        if "Fault" in answer:
            raise QuickbooksError(
                f"{self.name} answered {method} {self.url}{path} with a fault: "
                f"{self.get_error_message(response)}"
            )
        return answer

    async def list_entities(self, entity: str, where: str = "") -> list[dict]:
        """Each ``entity``, such as ``Customer``, that the WHERE clause ``where`` finds, or each
        one with no clause: ``GET /query``. The client asks for the next page of 1,000 entities
        until a page holds fewer."""
        statement = f"SELECT * FROM {entity}" + (f" WHERE {where}" if where else "")
        entities = []
        while True:
            query = f"{statement} STARTPOSITION {len(entities) + 1} MAXRESULTS {PAGE_SIZE}"
            answer = await self.request("GET", "/query", params={"query": query})
            # Intuit leaves the entity out of the answer to a query that finds none.
            page = answer["QueryResponse"].get(entity, [])
            entities += page
            if len(page) < PAGE_SIZE:
                return entities

    async def list_customers(self, where: str = "") -> list[dict]:
        """The customers that ``where`` finds, such as ``Active = true``."""
        return await self.list_entities("Customer", where)

    async def list_invoices(self, where: str = "") -> list[dict]:
        """The invoices that ``where`` finds, such as ``Balance > '0'``."""
        return await self.list_entities("Invoice", where)

    async def get_item(self, item_id: str) -> dict:
        """The item ``item_id``: ``GET /item/{item_id}``."""
        return (await self.request("GET", f"/item/{quote(item_id, safe='')}"))["Item"]

    async def create_estimate(self, estimate: dict, *, request_id: str) -> dict:
        """Create ``estimate``, Intuit's JSON of an Estimate, and return the estimate that
        QuickBooks made: ``POST /estimate``. The client adds no currency and no tax. QuickBooks
        sends the first answer again to a request that comes again with the same
        ``request_id``, so a create that runs again with it creates nothing."""
        answer = await self.request(
            "POST", "/estimate", json=estimate, params={"requestid": request_id}
        )
        return answer["Estimate"]

    async def update_estimate(
        self, estimate_id: str, changes: dict, *, sync_token: str, request_id: str
    ) -> dict:
        """Set the fields of ``changes`` on the estimate ``estimate_id``, keep its other fields,
        and return the estimate: a sparse update, ``POST /estimate``. ``sync_token`` is the
        ``SyncToken`` of the estimate as the caller read it. QuickBooks refuses the update with
        Stale Object Error, code 5010, when the estimate changed since. A request that comes
        again with the same ``request_id`` gets the first answer again."""
        estimate = {**changes, "Id": estimate_id, "SyncToken": sync_token, "sparse": True}
        answer = await self.request(
            "POST", "/estimate", json=estimate, params={"requestid": request_id}
        )
        return answer["Estimate"]
