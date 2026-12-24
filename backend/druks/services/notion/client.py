from collections import deque
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from operator import itemgetter
from urllib.parse import quote
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx

from druks.services.client import ServiceClient
from druks.settings import get_settings

from .exceptions import NotionError

NOTION_VERSION = "2026-12-01"
PAGE_SIZE = 100
MAX_NEW_PAGES = 50


def plain_text(parts: list[dict]) -> str:
    return "".join(part["plain_text"] for part in parts)


def time_with_offset(value: str, time_zone: str | None) -> str:
    moment = datetime.fromisoformat(value)

    if not moment.tzinfo:
        moment = moment.replace(tzinfo=ZoneInfo(time_zone or get_settings().timezone))
    return moment.isoformat()


class NotionClient(ServiceClient):
    """Notion's API, as one connection. Each API call sends Notion's JSON as it is, and returns
    Notion's answer. A list call returns the results of each page of the list, in order.
    The step call ``read_page`` gives plain values and the text of the page, and
    ``list_pages`` gives plain values of each page of a data source.
    ``list_new_pages`` and ``list_edited_pages``, the calls of watchers, return a position
    and the fields of each page that they give."""

    name = "Notion"
    error = NotionError
    calls = ("list_new_pages", "list_edited_pages", "list_pages", "read_page")

    def __init__(self, host: str, api_key: str) -> None:
        self.url = f"https://{host}"
        self.headers = {"Authorization": f"Bearer {api_key}", "Notion-Version": NOTION_VERSION}

    def get_error_message(self, response: httpx.Response) -> str:
        error = response.json()
        return f"{error['code']}: {error['message']}"

    def get_error(self, response: httpx.Response, message: str) -> NotionError:
        if response.status_code == 401:
            # Notion refuses an expired token as it refuses a wrong one.
            message += " Paste the current API token of the connection on the Notion card."
        return NotionError(message)

    async def list_results(self, method: str, path: str, **values) -> list[dict]:
        """The results of each page of the list that ``method`` reads at ``path``, in order.
        Notion takes the page size and the cursor of a GET in its query, and of a POST in its
        body."""
        part = "params" if method == "GET" else "json"
        values[part] = {**values.get(part, {}), "page_size": PAGE_SIZE}
        page = await self.request(method, path, **values)
        results = page["results"]
        while page["has_more"]:
            values[part] = {**values[part], "start_cursor": page["next_cursor"]}
            page = await self.request(method, path, **values)
            results += page["results"]
        return results

    async def search(
        self, body: dict | None = None, *, filter_properties: Sequence[str] = ()
    ) -> list[dict]:
        """The pages and data sources shared with the connection that ``body`` finds:
        ``POST /v1/search``. A page holds its title property and each property that
        ``filter_properties`` names."""
        return await self.list_results(
            "POST",
            "/v1/search",
            params=[("filter_properties", name) for name in filter_properties],
            json=body or {},
        )

    async def get_page(self, page_id: str) -> dict:
        """The page with each of its properties: ``GET /v1/pages/{page_id}``."""
        return await self.request("GET", f"/v1/pages/{page_id}")

    async def list_block_children(self, block_id: str) -> list[dict]:
        """The first level of children of the block or the page ``block_id``:
        ``GET /v1/blocks/{block_id}/children``."""
        return await self.list_results("GET", f"/v1/blocks/{block_id}/children")

    async def get_plain_values(self, page_id: str, name: str, page_property: dict) -> dict:
        """The plain value of ``page_property`` of the page ``page_id``, under ``name``. A
        date also gives its end, under ``<name>_end``. A property of a kind that the client
        does not read gives nothing."""
        kind = page_property["type"]
        value = page_property[kind]

        # A page gives at most 25 references. Only a relation tells us when it has more.
        if page_property.get("has_more") or (
            kind in ("people", "title", "rich_text") and len(value) >= 25
        ):
            items = await self.list_results(
                "GET", f"/v1/pages/{page_id}/properties/{page_property['id']}"
            )
            value = [item[kind] for item in items]

        match kind:
            case "status" | "select":
                return {name: value and value["name"]}
            case "multi_select":
                return {name: [option["name"] for option in value]}
            case "title" | "rich_text":
                return {name: plain_text(value)}
            case "people":
                emails = []

                for user in value:
                    if "person" not in user:
                        user = await self.request("GET", f"/v1/users/{user['id']}")
                    if not (email := user.get("person", {}).get("email")):
                        raise NotionError(
                            f"Notion gives no email for a user in '{name}'. Choose a person "
                            "and give the connection User information with email addresses."
                        )
                    emails.append(email)
                return {name: emails}
            case "relation":
                return {name: [related["id"] for related in value]}
            case "number" | "checkbox" | "url" | "email":
                return {name: value}
            case "files":
                return {name: [file[file["type"]]["url"] for file in value]}
            case "date":
                # A date with no end gives a null end, so that a row loses the end
                # that an earlier read gave it.
                times = {name: None, f"{name}_end": None}
                if value:
                    zone = value["time_zone"]
                    times[name] = time_with_offset(value["start"], zone)
                    if value["end"]:
                        times[f"{name}_end"] = time_with_offset(value["end"], zone)
                return times
        return {}

    async def read_page(self, page_id: str) -> dict:
        """Give the properties by name and the text of each block in page order."""
        page_id = quote(page_id, safe="")
        page = await self.get_page(page_id)
        properties = {}

        for name, page_property in page["properties"].items():
            properties |= await self.get_plain_values(page_id, name, page_property)

        lines = []
        blocks = deque(await self.list_block_children(page_id))

        while blocks:
            block = blocks.popleft()
            content = block[block["type"]]

            if "rich_text" in content:
                lines.append(plain_text(content["rich_text"]))
            if block["has_children"]:
                children = await self.list_block_children(block["id"])
                blocks.extendleft(reversed(children))

        return {
            "properties": properties,
            "body": "\n".join(lines),
            "url": page["url"],
            "edited_at": page["last_edited_time"],
            "is_trashed": page["in_trash"],
        }

    async def query_data_source(
        self,
        data_source_id: str,
        body: dict | None = None,
        *,
        filter_properties: Sequence[str] = (),
    ) -> list[dict]:
        """The pages of the data source that ``body`` finds:
        ``POST /v1/data_sources/{data_source_id}/query``. A page holds its title property and
        each property that ``filter_properties`` names."""
        return await self.list_results(
            "POST",
            f"/v1/data_sources/{data_source_id}/query",
            params=[("filter_properties", name) for name in filter_properties],
            json=body or {},
        )

    async def list_pages(self, data_source_id: str, properties: dict[str, str]) -> dict:
        """Give ``pages``, one for each page of the data source. A page has its ``page_id``
        and its ``url``. Each name of ``properties`` maps to the exact name of a property,
        and the page has the value of that property under the name, as ``read_page`` gives
        it. Notion leaves out each page that is archived or in the trash."""
        listed_pages = await self.query_data_source(
            quote(data_source_id, safe=""),
            # A wiki gives the data sources of its databases too.
            {"result_type": "page"},
            filter_properties=list(properties.values()),
        )
        pages = []
        for listed_page in listed_pages:
            page = {"page_id": listed_page["id"], "url": listed_page["url"]}
            for name, property_name in properties.items():
                # Notion refuses a name that the data source does not have. It takes
                # the ID of a property, and gives that property under its name.
                page_property = listed_page["properties"].get(property_name)
                if not page_property:
                    raise NotionError(
                        f"Notion gives no property with the name '{property_name}'. Give "
                        "the name of the property in 'properties', not its ID."
                    )
                values = await self.get_plain_values(listed_page["id"], name, page_property)
                if not values:
                    raise NotionError(
                        f"'{property_name}' is a property of the kind "
                        f"'{page_property['type']}', and list_pages does not read that "
                        "kind. Name another property in 'properties'."
                    )
                if taken_names := page.keys() & values.keys():
                    raise NotionError(
                        f"The answer of list_pages has '{min(taken_names)}' two times. "
                        f"Give '{property_name}' another name in 'properties'."
                    )
                page |= values
            pages.append(page)
        return {"pages": pages}

    async def list_new_pages(
        self, position: dict | None, *, database: str | None = None
    ) -> tuple[dict, list[dict]]:
        """The new pages of the databases of the connection since ``position``, in the
        order of their creation, and the position after them. A call gives at most
        ``MAX_NEW_PAGES`` pages, and the next call gives the rest. With no position, the
        call gives the position of now and no page. With ``database``, the call queries
        only the data sources of the database with that ID. It queries each data source
        that Search finds, so it never gives a page that is not in a database.

        Notion keeps the time of creation to the minute. So the position holds a minute,
        and the IDs of the pages of that minute or later that a call gave or found. The
        next call reads from that minute and leaves those pages out. When a call gives
        each new page that it finds, the minute becomes the minute before the call. So a
        database that the workspace shares later gives only the pages that someone adds
        after that. The minute before, and not the minute of the call, keeps a page that
        a query shows a moment late, or that a clock a little ahead of Notion's puts
        before the call."""
        # The form of Notion's created_time, so that a minute and a created_time compare as text.
        minute_before = f"{datetime.now(UTC) - timedelta(minutes=1):%Y-%m-%dT%H:%M:00.000Z}"
        minute = position["minute"] if position else minute_before
        data_sources = await self.search({"filter": {"property": "object", "value": "data_source"}})
        # ast-grep-ignore: rule-2 -- An empty ID fails as a wrong one does, not as no ID.
        if database is not None:
            # The URL of a database holds its ID without dashes, and the API gives it with them.
            database = str(UUID(database))
            data_sources = [
                data_source
                for data_source in data_sources
                if data_source["parent"]["database_id"] == database
            ]
        query = {
            "filter": {"timestamp": "created_time", "created_time": {"on_or_after": minute}},
            "sorts": [{"timestamp": "created_time", "direction": "ascending"}],
            # A wiki gives the data sources of its databases too.
            "result_type": "page",
        }
        pages = []
        for data_source in data_sources:
            pages += await self.query_data_source(data_source["id"], query)
        # A page that moves to another data source during the call comes in both queries.
        pages = sorted(
            {page["id"]: page for page in pages}.values(), key=itemgetter("created_time")
        )
        seen = set(position["seen"]) if position else {page["id"] for page in pages}
        unseen = [page for page in pages if page["id"] not in seen]
        new_pages = unseen[:MAX_NEW_PAGES]
        seen.update(page["id"] for page in new_pages)
        if len(unseen) > MAX_NEW_PAGES:
            minute = new_pages[-1]["created_time"]
        else:
            minute = max(minute, minute_before)
        position = {
            "minute": minute,
            "seen": [
                page["id"]
                for page in pages
                if page["id"] in seen and page["created_time"] >= minute
            ],
        }
        items = [
            {
                "page_id": page["id"],
                "database_id": page["parent"]["database_id"],
                # Each data source gives its title property a name of its own.
                "title": "".join(
                    text["plain_text"]
                    for value in page["properties"].values()
                    if value["type"] == "title"
                    for text in value["title"]
                ),
                "url": page["url"],
                "created_by": page["created_by"]["id"],
                "created_at": page["created_time"],
            }
            for page in new_pages
        ]
        return position, items

    async def list_edited_pages(
        self,
        position: dict | None,
        *,
        database: str | None = None,
        include_existing: bool = False,
    ) -> tuple[dict, list[dict]]:
        """The pages that someone edited since ``position``, once each, in the order of
        their last edit, and the next position. With no position, the call gives no page,
        or each page with ``include_existing``.

        Notion keeps the time of an edit to the minute. A call reads from the saved minute
        up to the minute before the call, and saves that minute. The margin keeps an edit
        that a query shows late, or that a clock ahead of Notion's hides."""
        minute_before = f"{datetime.now(UTC) - timedelta(minutes=1):%Y-%m-%dT%H:%M:00.000Z}"
        minute = position["minute"] if position else minute_before
        data_sources = await self.search({"filter": {"property": "object", "value": "data_source"}})
        # ast-grep-ignore: rule-2 -- An empty ID fails as a wrong one does, not as no ID.
        if database is not None:
            database = str(UUID(database))
            data_sources = [
                data_source
                for data_source in data_sources
                if data_source["parent"]["database_id"] == database
            ]
        edits = [{"timestamp": "last_edited_time", "last_edited_time": {"before": minute_before}}]
        if position or not include_existing:
            edits.append(
                {"timestamp": "last_edited_time", "last_edited_time": {"on_or_after": minute}}
            )
        query = {
            "filter": {"and": edits},
            "sorts": [{"timestamp": "last_edited_time", "direction": "ascending"}],
            "result_type": "page",
        }
        pages = []
        for data_source in data_sources:
            pages += await self.query_data_source(data_source["id"], query)
        pages = sorted(
            {page["id"]: page for page in pages}.values(), key=itemgetter("last_edited_time")
        )
        items = [
            {
                "page_id": page["id"],
                "database_id": page["parent"]["database_id"],
                "title": "".join(
                    text["plain_text"]
                    for value in page["properties"].values()
                    if value["type"] == "title"
                    for text in value["title"]
                ),
                "url": page["url"],
                "edited_by": page["last_edited_by"]["id"],
                "edited_at": page["last_edited_time"],
            }
            for page in pages
        ]
        return {"minute": max(minute, minute_before)}, items

    async def create_page(self, body: dict) -> dict:
        """``POST /v1/pages``. A create that runs again makes a second page."""
        return await self.request("POST", "/v1/pages", json=body)

    async def update_page(self, page_id: str, body: dict) -> dict:
        """``PATCH /v1/pages/{page_id}``"""
        return await self.request("PATCH", f"/v1/pages/{page_id}", json=body)

    async def append_block_children(self, block_id: str, body: dict) -> dict:
        """Add the blocks of ``body``, at most 100, to the block or the page ``block_id``:
        ``PATCH /v1/blocks/{block_id}/children``. An append that runs again adds them again."""
        return await self.request("PATCH", f"/v1/blocks/{block_id}/children", json=body)
