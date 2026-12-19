import time
from datetime import datetime
from urllib.parse import quote

import httpx

from druks.services.client import ServiceClient

from .exceptions import ZendeskError

# The most tickets that an export of a search gives in one page.
SEARCH_PAGE_SIZE = 1000
# The most comments that Zendesk gives in one page.
COMMENTS_PAGE_SIZE = 100
# How many new tickets one call of list_new_tickets gives. Its position keeps the rest.
TICKETS_PER_POLL = 50
# Zendesk takes 10 requests of its incremental exports in a minute for each account, and the
# other clients of the account share them. So a call reads at most this many pages of up to
# 1,000 tickets.
EXPORT_PAGES_PER_POLL = 3
# The most new tickets that a position keeps. A position forgets a ticket only when a read
# reaches the end of the export, so a long backlog fills it.
MOST_SELECTED_TICKETS = 10_000
# The longest that a new ticket can stay out of the export and still come. The export leaves
# out the last minute, so a ticket that changes in the minute before each read, as a
# conversation of messaging does, stays out until its changes stop.
MOST_HIDDEN_SECONDS = 60 * 60
# Zendesk documents no answer for a cursor that it no longer has, so list_new_tickets takes a
# client error for its saved cursor as one. A refused grant, a role that cannot read the
# export, and the rate limit do not lose the cursor, and a later call gets past them.
LOST_CURSOR_STATUSES = set(range(400, 500)) - {401, 403, 429}


def get_position_of_now() -> dict:
    """The position of ``list_new_tickets`` that starts now. Its first read of the export
    starts at now, and a ticket created before now is not new."""
    now = int(time.time())
    return {
        "cursor": None,
        "created_since": now,
        "exported_until": now,
        "selected_tickets": {},
        "waiting_tickets": [],
    }


def ticket_path(ticket_id: int) -> str:
    """The API path of the ticket ``ticket_id``."""
    return f"/api/v2/tickets/{quote(str(ticket_id), safe='')}"


def check_comment(body: dict) -> None:
    """Refuse a comment of ``body`` that does not say whether the requester sees it. Zendesk
    gives such a comment the ``public`` of the first comment of the ticket, so an internal note
    could reach the requester."""
    comment = body["ticket"].get("comment")
    if comment and "public" not in comment:
        raise ValueError(
            'A comment must say whether the requester sees it. Add "public": false for an '
            'internal note, or "public": true for a reply.'
        )


class ZendeskClient(ServiceClient):
    """Zendesk's Ticketing API at one account, as the user who approved the install. Each call
    sends Zendesk's JSON as it is, and returns Zendesk's answer. A search and a list of comments
    return the items of each page, in order. ``list_new_tickets`` gives the fields of an event
    for each new ticket."""

    name = "Zendesk"
    error = ZendeskError

    def __init__(self, subdomain: str, access_token: str) -> None:
        self.url = f"https://{subdomain}.zendesk.com"
        self.headers = {"Authorization": f"Bearer {access_token}"}

    def get_error(self, response: httpx.Response, message: str) -> ZendeskError:
        return ZendeskError(message, status_code=response.status_code)

    def get_error_message(self, response: httpx.Response) -> str:
        try:
            error = response.json()
            reasons = [error["error"], error.get("description", "")]
            reasons += [
                f"{field}: {problem['description']}"
                for field, problems in error.get("details", {}).items()
                for problem in problems
            ]
            return ": ".join(reason for reason in reasons if reason)
        except TypeError:
            # An error of Zendesk's API layer, not of a record, does not have this shape.
            return response.reason_phrase

    async def list_pages(self, path: str, key: str, params: dict) -> list[dict]:
        """The items under ``key`` of each page at ``path``, in order. The client asks the host
        of the account for the page after each cursor, and does not follow the address of the
        next page that an answer names, so the access token goes to no other host."""
        page = await self.request("GET", path, params=params)
        items = page[key]
        while page["meta"]["has_more"]:
            cursor = {"page[after]": page["meta"]["after_cursor"]}
            page = await self.request("GET", path, params={**params, **cursor})
            items += page[key]
        return items

    async def search_tickets(self, query: str) -> list[dict]:
        """The tickets that ``query`` finds, in the order that Zendesk created them:
        ``GET /api/v2/search/export``. ``query`` is Zendesk's search syntax, such as
        ``status:open requester:ana@example.com``. Zendesk keeps the cursor of a page for one
        hour."""
        return await self.list_pages(
            "/api/v2/search/export",
            "results",
            {"query": query, "filter[type]": "ticket", "page[size]": SEARCH_PAGE_SIZE},
        )

    async def get_ticket(self, ticket_id: int) -> dict:
        """``GET /api/v2/tickets/{ticket_id}``. The ``updated_at`` of the ticket is the
        ``updated_stamp`` of an update that must not overwrite a change made since."""
        return await self.request("GET", ticket_path(ticket_id))

    async def list_comments(self, ticket_id: int) -> list[dict]:
        """The comments of the ticket, oldest first:
        ``GET /api/v2/tickets/{ticket_id}/comments``."""
        return await self.list_pages(
            f"{ticket_path(ticket_id)}/comments", "comments", {"page[size]": COMMENTS_PAGE_SIZE}
        )

    async def get_ticket_changes(
        self, *, cursor: str | None = None, start_time: int | None = None
    ) -> dict:
        """One page of the tickets that changed after ``cursor``, the ``after_cursor`` of an
        earlier page, or with no cursor since ``start_time``, in Unix seconds:
        ``GET /api/v2/incremental/tickets/cursor``. Zendesk gives each ticket at its last
        change, up to 1,000 in a page, and leaves out the last minute. Only an admin can read
        this export."""
        params = {"cursor": cursor} if cursor else {"start_time": start_time}
        return await self.request("GET", "/api/v2/incremental/tickets/cursor", params=params)

    async def list_new_tickets(self, position: dict | None) -> tuple[dict, list[dict]]:
        """The position to go on from, and the tickets that people created since
        ``position``, as the fields of the event ``zendesk.ticket_created``. With no position,
        the call gives the position of now and no ticket. A call gives at most
        ``TICKETS_PER_POLL`` tickets, in the order of the export. The position keeps the rest
        of the last page that it read, and the next call gives them first.

        A ticket is new when it was created at ``created_since`` or later, and is not in
        ``selected_tickets``, so a later comment or status gives nothing. The export gives a
        ticket at its last change, so a ticket that changed before the export reached it comes
        later. So when this read reaches the end of the export, the call moves
        ``created_since`` only to ``MOST_HIDDEN_SECONDS`` before ``exported_until``, the
        newest change of an earlier read that reached the end too. Then it forgets the
        selected tickets created before ``created_since``.

        When Zendesk refuses the saved cursor with a status of ``LOST_CURSOR_STATUSES``, the
        call gives the tickets that wait, and goes on from now."""
        if not position:
            return get_position_of_now(), []
        cursor = position["cursor"]
        created_since = position["created_since"]
        exported_until = newest_change = position["exported_until"]
        selected_tickets = dict(position["selected_tickets"])
        waiting_tickets = list(position["waiting_tickets"])
        if len(selected_tickets) >= MOST_SELECTED_TICKETS:
            raise ZendeskError(
                f"The position holds {len(selected_tickets)} new tickets, the most that "
                "list_new_tickets keeps. It forgets a ticket only when a call reads to the end of "
                "the export, and no call did for a long time. To go on from now, call "
                "list_new_tickets with no position. For the watcher, add a local Watcher file "
                "that emits zendesk.ticket_created under a new name."
            )
        pages = 0
        is_caught_up = False
        while (
            len(waiting_tickets) < TICKETS_PER_POLL
            and pages < EXPORT_PAGES_PER_POLL
            and not is_caught_up
        ):
            try:
                page = await self.get_ticket_changes(cursor=cursor, start_time=created_since)
            except ZendeskError as error:
                if cursor and not pages and error.status_code in LOST_CURSOR_STATUSES:
                    return get_position_of_now(), waiting_tickets
                raise
            pages += 1
            for ticket in page["tickets"]:
                ticket_id = str(ticket["id"])
                creation_time = int(datetime.fromisoformat(ticket["created_at"]).timestamp())
                if creation_time >= created_since and ticket_id not in selected_tickets:
                    selected_tickets[ticket_id] = creation_time
                    waiting_tickets.append(
                        {
                            "ticket_id": ticket_id,
                            "subject": ticket["subject"],
                            "requester": str(ticket["requester_id"]),
                            "priority": ticket["priority"],
                            "status": ticket["status"],
                            "url": f"{self.url}/agent/tickets/{ticket_id}",
                            "created_at": ticket["created_at"],
                        }
                    )
                newest_change = max(newest_change, ticket["generated_timestamp"])
            cursor = page["after_cursor"]
            is_caught_up = page["end_of_stream"]
        if is_caught_up:
            # A ticket created before created_since came in this read or an earlier one,
            # unless changes kept it out of each read for longer than MOST_HIDDEN_SECONDS.
            created_since = max(created_since, exported_until - MOST_HIDDEN_SECONDS)
            exported_until = newest_change
            selected_tickets = {
                ticket_id: creation_time
                for ticket_id, creation_time in selected_tickets.items()
                if creation_time >= created_since
            }
        position = {
            "cursor": cursor,
            "created_since": created_since,
            "exported_until": exported_until,
            "selected_tickets": selected_tickets,
            "waiting_tickets": waiting_tickets[TICKETS_PER_POLL:],
        }
        return position, waiting_tickets[:TICKETS_PER_POLL]

    async def create_ticket(self, body: dict, *, idempotency_key: str) -> dict:
        """Create the ticket of ``body``, and return Zendesk's answer, which holds the ticket:
        ``POST /api/v2/tickets``. The ``comment`` of the ticket is its description, and says
        ``public``. Zendesk creates one ticket for each ``idempotency_key`` in two hours. A
        create with the same key and the same body gets the first answer."""
        check_comment(body)
        return await self.request(
            "POST", "/api/v2/tickets", json=body, headers={"Idempotency-Key": idempotency_key}
        )

    async def update_ticket(self, ticket_id: int, body: dict, *, updated_stamp: str = "") -> dict:
        """Set the fields that ``body`` holds on the ticket, and add its ``comment``, which says
        ``public``: ``PUT /api/v2/tickets/{ticket_id}``. With ``updated_stamp``, the
        ``updated_at`` of the ticket as the caller read it, Zendesk refuses the update with HTTP
        409 when someone changed the ticket since. Zendesk documents an idempotency key only
        for a create, so an update that runs again adds its comment again."""
        check_comment(body)
        if updated_stamp:
            ticket = {**body["ticket"], "safe_update": True, "updated_stamp": updated_stamp}
            body = {**body, "ticket": ticket}
        return await self.request("PUT", ticket_path(ticket_id), json=body)
