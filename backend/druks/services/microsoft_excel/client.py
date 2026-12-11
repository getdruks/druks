from urllib.parse import quote

from druks.services.microsoft import MicrosoftClient


def workbook_path(drive_id: str, item_id: str) -> str:
    """The path of the workbook of the drive item ``item_id`` in the drive ``drive_id``."""
    return f"/v1.0/drives/{quote(drive_id, safe='')}/items/{quote(item_id, safe='')}/workbook"


def range_path(worksheet: str, address: str) -> str:
    """The path of the range ``address`` on ``worksheet``, encoded for OData and for the URL."""
    return "/worksheets/{}/range(address='{}')".format(
        quote(worksheet, safe=""), quote(address.replace("'", "''"), safe="")
    )


class MicrosoftExcelClient(MicrosoftClient):
    """The workbook calls of Microsoft Graph, on .xlsx files in OneDrive for Business and
    SharePoint. Each call is one request with no workbook session, so Graph saves each change
    at once. It sends Graph's JSON as it is, and returns Graph's answer."""

    async def list_worksheets(self, drive_id: str, item_id: str) -> dict:
        return await self.request("GET", f"{workbook_path(drive_id, item_id)}/worksheets")

    async def list_tables(self, drive_id: str, item_id: str) -> dict:
        return await self.request("GET", f"{workbook_path(drive_id, item_id)}/tables")

    async def get_range(self, drive_id: str, item_id: str, worksheet: str, address: str) -> dict:
        """The cells of ``address`` on ``worksheet``: their values, formulas, text and number
        formats."""
        path = workbook_path(drive_id, item_id) + range_path(worksheet, address)
        return await self.request("GET", path)

    async def update_range(
        self, drive_id: str, item_id: str, worksheet: str, address: str, body: dict
    ) -> dict:
        path = workbook_path(drive_id, item_id) + range_path(worksheet, address)
        return await self.request("PATCH", path, json=body)

    async def add_table_rows(self, drive_id: str, item_id: str, table: str, body: dict) -> dict:
        """Add the rows of ``body`` to the end of ``table``, its name or id. Graph takes no
        idempotency key, so a call that runs again adds the rows again."""
        path = f"{workbook_path(drive_id, item_id)}/tables/{quote(table, safe='')}/rows"
        return await self.request("POST", path, json=body)
