from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import SalesforceError

# The version of the REST API that came with Salesforce's Winter '27 release. Each call names
# it, so an answer keeps its shape.
API_VERSION = "68.0"


def sobject_path(sobject: str, *keys: str) -> str:
    """The API path of the object ``sobject``, such as ``Contact``, or of its record that ``keys``
    name: the ID of the record, or the name of an external ID field and its value."""
    return "".join(f"/{quote(part, safe='')}" for part in ("sobjects", sobject, *keys))


class SalesforceClient(ServiceClient):
    """Salesforce's REST API at one org, as the user of one sign-in. Each call sends the fields
    of a record by their API names, such as ``{"LastName": "Costa"}``, and returns Salesforce's
    answer."""

    name = "Salesforce"
    error = SalesforceError

    def __init__(self, my_domain: str, access_token: str) -> None:
        self.url = f"https://{my_domain}.my.salesforce.com/services/data/v{API_VERSION}"
        self.headers = {"Authorization": f"Bearer {access_token}"}

    def get_error_message(self, response: httpx.Response) -> str:
        if response.status_code == 300:
            # Salesforce refuses an upsert with 300 when more than one record has its external
            # ID, and lists those records.
            return f"More than one record has this external ID: {response.text}"
        return "; ".join(f"{error['errorCode']}: {error['message']}" for error in response.json())

    async def query(self, soql: str, *, max_records: int = 2000) -> list[dict]:
        """The records that ``soql`` finds: ``GET /query``. ``soql`` is a query of Salesforce's
        SOQL, such as ``SELECT Id, Name FROM Contact WHERE Email = 'bea@example.com' LIMIT 10``.
        The client reads each page of the answer, and refuses a query that finds more than
        ``max_records`` records before it reads a second page. It asks the host of the org for
        the page after each query locator, and does not follow the address of the next page
        that an answer names, so the access token goes to no other host."""
        page = await self.request("GET", "/query", params={"q": soql})
        if page["totalSize"] > max_records:
            raise SalesforceError(
                f"The query finds {page['totalSize']} records, more than {max_records}. Give it "
                "a LIMIT, or a larger max_records."
            )
        records = page["records"]
        while not page["done"]:
            locator = page["nextRecordsUrl"].rsplit("/", 1)[1]
            page = await self.request("GET", f"/query/{quote(locator, safe='')}")
            records += page["records"]
        return records

    async def get_record(
        self, sobject: str, record_id: str, fields: list[str] | None = None
    ) -> dict:
        """The record ``record_id`` of ``sobject``: ``GET /sobjects/{sobject}/{record_id}``.
        With ``fields``, such as ``["Name", "Email"]``, the record holds only those fields."""
        params = {"fields": ",".join(fields)} if fields else {}
        return await self.request("GET", sobject_path(sobject, record_id), params=params)

    async def create_record(self, sobject: str, fields: dict) -> dict:
        """Create a record of ``sobject`` with ``fields``, and return Salesforce's answer, which
        holds the ID of the record: ``POST /sobjects/{sobject}``. Salesforce documents no
        idempotency key for a create, so a create that runs again creates another record."""
        return await self.request("POST", sobject_path(sobject), json=fields)

    async def update_record(self, sobject: str, record_id: str, fields: dict) -> None:
        """Set ``fields`` on the record ``record_id`` of ``sobject``:
        ``PATCH /sobjects/{sobject}/{record_id}``. An update that runs again sets the same
        fields again."""
        await self.request("PATCH", sobject_path(sobject, record_id), json=fields)

    async def upsert_record(
        self, sobject: str, external_id_field: str, external_id: str, fields: dict
    ) -> dict:
        """Set ``fields`` on the record of ``sobject`` whose ``external_id_field`` holds
        ``external_id``, or create that record when no record holds it:
        ``PATCH /sobjects/{sobject}/{external_id_field}/{external_id}``. Salesforce's answer
        holds the ID of the record and ``created``. An upsert that runs again finds the record
        that the first one created, and sets the same fields again."""
        return await self.request(
            "PATCH", sobject_path(sobject, external_id_field, external_id), json=fields
        )
