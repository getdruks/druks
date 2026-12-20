from datetime import UTC, datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from druks.services.client import ServiceClient
from druks.settings import get_settings

from .exceptions import UmamiError

WEBSITES_PAGE_SIZE = 100
# How many requests for the tags of one website on one day a call of list_daily_visits
# makes. The next call makes the rest.
REQUESTS_PER_POLL = 100


def website_path(website_id: str) -> str:
    return f"/api/websites/{quote(website_id, safe='')}"


class UmamiClient(ServiceClient):
    name = "Umami"
    error = UmamiError
    calls = ("list_daily_visits",)

    def __init__(self, url: str, api_key: str) -> None:
        self.url = url
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def get_error(self, response: httpx.Response, message: str) -> UmamiError:
        return UmamiError(message, status_code=response.status_code)

    def get_error_message(self, response: httpx.Response) -> str:
        try:
            return response.json()["error"]["message"]
        except TypeError:
            # A server in front of Umami can answer with JSON of another shape.
            return response.reason_phrase

    async def list_websites(self) -> list[dict]:
        """Each website of the user of the key, from each page of ``GET /api/websites``."""
        websites, page = [], 1
        while True:
            answer = await self.request(
                "GET", "/api/websites", params={"page": page, "pageSize": WEBSITES_PAGE_SIZE}
            )
            websites += answer["data"]
            # A website that someone deletes during the call leaves the last page empty.
            if not answer["data"] or len(websites) >= answer["count"]:
                return websites
            page += 1

    async def get_website(self, website_id: str) -> dict | None:
        return await self.request("GET", website_path(website_id))

    async def create_website(self, body: dict) -> dict:
        return await self.request("POST", "/api/websites", json=body)

    async def update_website(self, website_id: str, body: dict) -> dict:
        return await self.request("POST", website_path(website_id), json=body)

    async def delete_website(self, website_id: str) -> dict:
        return await self.request("DELETE", website_path(website_id))

    async def list_daily_visits(
        self, position: dict | None, *, website: str | None = None
    ) -> tuple[dict, list[dict]]:
        """The page views of each ``utm_content`` tag of each website of the user of the key,
        on each day that ended in the installation timezone after the position. With
        ``website``, the call reads only the website with that ID. With no position, the
        position is yesterday, so the first day read is today, once it ends.

        Each website of each day is one request: the days oldest first, and the websites of
        a day in the order of their IDs. A call makes at most ``REQUESTS_PER_POLL`` of
        them, and the next call makes the rest. So the position holds ``last_day``, the
        last day with each website read, and ``last_website``, the ID of the last website
        read of the day after it, or an empty text."""
        zone = ZoneInfo(get_settings().timezone)
        today = datetime.now(zone).date()
        if not position:
            return {"last_day": (today - timedelta(days=1)).isoformat(), "last_website": ""}, []
        last_day = datetime.fromisoformat(position["last_day"]).date()
        last_website = position["last_website"]
        ended_days = [
            last_day + timedelta(days=number) for number in range(1, (today - last_day).days)
        ]
        if not ended_days:
            return position, []
        domains = {
            listed_website["id"]: listed_website["domain"]
            for listed_website in await self.list_websites()
            if not website or listed_website["id"] == website
        }
        visits = []
        requests_left = REQUESTS_PER_POLL
        for day in ended_days:
            # Each midnight has the offset of its own date, so a day on which the clocks
            # change has 23 or 25 hours.
            start = datetime.combine(day, datetime.min.time(), zone)
            end = datetime.combine(day + timedelta(days=1), datetime.min.time(), zone)
            params = {
                "type": "utm_content",
                "startAt": int(start.timestamp() * 1000),
                # Umami counts a view at endAt too, so the day ends 1 ms before the next one.
                "endAt": int(end.timestamp() * 1000) - 1,
            }
            unread = sorted(website_id for website_id in domains if website_id > last_website)
            polled = unread[:requests_left]
            for website_id in polled:
                tags = await self.request(
                    "GET", f"{website_path(website_id)}/utm/metrics", params=params
                )
                observed_at = datetime.now(UTC)
                visits += [
                    {
                        "website_id": website_id,
                        "domain": domains[website_id],
                        "utm_content": tag["utm"],
                        "day": day.isoformat(),
                        "pageviews": tag["views"],
                        "observed_at": observed_at,
                    }
                    for tag in tags
                ]
                last_website = website_id
            requests_left -= len(polled)
            if len(polled) < len(unread):
                break
            last_day, last_website = day, ""
        return {"last_day": last_day.isoformat(), "last_website": last_website}, visits
