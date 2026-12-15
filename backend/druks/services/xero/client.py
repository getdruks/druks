from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import XeroError

# The paths of the Accounting API begin here. The connections of a grant are outside it.
ACCOUNTING_API = "/api.xro/2.0"
# The most records that Xero gives in one page.
PAGE_SIZE = 1000


def check_invoice(invoice: dict) -> None:
    """Refuse an ``invoice`` that is not a draft sales invoice, or that does not name its contact,
    its currency, its line items, and the account code and the tax type of each line item. Xero
    gives a line item without a tax type the tax rate of its account, so the app names each value
    that the draft bills."""
    if invoice.get("Type", "ACCREC") != "ACCREC" or invoice.get("Status", "DRAFT") != "DRAFT":
        raise ValueError(
            "The client creates only a draft sales invoice. Leave out Type and Status, or give "
            'Type "ACCREC" and Status "DRAFT".'
        )
    line_items = invoice.get("LineItems", [])
    values = [invoice.get("Contact", {}).get("ContactID"), invoice.get("CurrencyCode"), line_items]
    values += [
        line_item.get(name) for line_item in line_items for name in ("AccountCode", "TaxType")
    ]
    if not all(values):
        raise ValueError(
            "An invoice must name each value that it bills. Give its Contact with a ContactID, "
            "its CurrencyCode, and its LineItems, each with an AccountCode and a TaxType."
        )


class XeroClient(ServiceClient):
    """Xero's Accounting API in one organisation, with the access token of one sign-in. Each call
    sends Xero's JSON as it is. A list returns the records of each page, in order, and a write
    returns the record of Xero's answer. Without ``tenant_id``, the client only lists the tenants
    of the sign-in.

    Each write sends its ``idempotency_key``. Xero keeps a key for six minutes. A write that runs
    again in that time, with the same key and the same body, gets the first answer, and Xero
    writes nothing. After six minutes, Xero takes it as a new write."""

    name = "Xero"
    error = XeroError

    def __init__(self, access_token: str, tenant_id: str = "") -> None:
        self.url = "https://api.xero.com"
        self.headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
        if tenant_id:
            # Each call of the Accounting API names its organisation. GET /connections names none.
            self.headers["xero-tenant-id"] = tenant_id

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        reasons = [error["Message"]]
        reasons += [
            problem["Message"]
            for element in error.get("Elements", [])
            for problem in element.get("ValidationErrors", [])
        ]
        return "; ".join(reasons)

    async def list_pages(self, path: str, key: str, params: dict) -> list[dict]:
        """The records under ``key`` of each page at ``path``, in order. Xero numbers the pages
        of an answer, so the client asks the host of the API for each page by its number."""
        params = {**params, "pageSize": PAGE_SIZE}
        page = await self.request("GET", path, params={**params, "page": 1})
        records = page[key]
        while page["pagination"]["page"] < page["pagination"]["pageCount"]:
            number = page["pagination"]["page"] + 1
            page = await self.request("GET", path, params={**params, "page": number})
            records += page[key]
        return records

    async def list_tenants(self) -> list[dict]:
        """The organisations that the sign-in reaches, each a connection with its ``tenantId`` and
        its ``tenantName``: ``GET /connections``."""
        return await self.request("GET", "/connections")

    async def list_contacts(self, **params) -> list[dict]:
        """The contacts of the organisation that ``params``, Xero's query parameters, find:
        ``GET /api.xro/2.0/Contacts``. Such as ``searchTerm="Costa"``."""
        return await self.list_pages(f"{ACCOUNTING_API}/Contacts", "Contacts", params)

    async def list_invoices(self, **params) -> list[dict]:
        """The sales invoices and the bills of the organisation that ``params``, Xero's query
        parameters, find: ``GET /api.xro/2.0/Invoices``. Such as ``Statuses="DRAFT"``. Each
        invoice has its line items."""
        return await self.list_pages(f"{ACCOUNTING_API}/Invoices", "Invoices", params)

    async def create_contact(self, contact: dict, *, idempotency_key: str) -> dict:
        """Create ``contact``, Xero's Contact, and return it: ``PUT /api.xro/2.0/Contacts``."""
        answer = await self.request(
            "PUT",
            f"{ACCOUNTING_API}/Contacts",
            json={"Contacts": [contact]},
            headers={"Idempotency-Key": idempotency_key},
        )
        return answer["Contacts"][0]

    async def update_contact(self, contact_id: str, contact: dict, *, idempotency_key: str) -> dict:
        """Set the fields of ``contact`` on the contact ``contact_id``, and return the contact:
        ``POST /api.xro/2.0/Contacts/{contact_id}``."""
        answer = await self.request(
            "POST",
            f"{ACCOUNTING_API}/Contacts/{quote(contact_id, safe='')}",
            json={"Contacts": [contact]},
            headers={"Idempotency-Key": idempotency_key},
        )
        return answer["Contacts"][0]

    async def create_draft_invoice(self, invoice: dict, *, idempotency_key: str) -> dict:
        """Create ``invoice``, Xero's Invoice, as a draft sales invoice, and return it:
        ``PUT /api.xro/2.0/Invoices``. The client sets ``Type`` ACCREC and ``Status`` DRAFT. It
        has no call that approves, sends or pays an invoice: a person approves the draft in
        Xero."""
        check_invoice(invoice)
        answer = await self.request(
            "PUT",
            f"{ACCOUNTING_API}/Invoices",
            json={"Invoices": [{**invoice, "Type": "ACCREC", "Status": "DRAFT"}]},
            headers={"Idempotency-Key": idempotency_key},
        )
        return answer["Invoices"][0]
