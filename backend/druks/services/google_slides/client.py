from urllib.parse import quote

from druks.services.google import GoogleClient


class GoogleSlidesClient(GoogleClient):
    """Three calls of the Google Slides API. Each sends Google's JSON as it is, and returns
    Google's answer."""

    async def get_presentation(self, presentation_id: str) -> dict:
        return await self.request("GET", f"/v1/presentations/{quote(presentation_id, safe='')}")

    async def create_presentation(self, title: str) -> dict:
        """Make a blank presentation named ``title``. A create that runs again makes a second
        presentation."""
        return await self.request("POST", "/v1/presentations", json={"title": title})

    async def batch_update(self, presentation_id: str, body: dict) -> dict:
        """Apply the ``requests`` of ``body`` to the presentation, all of them or none. ``body``
        can also hold ``writeControl``. A batch that runs again applies its requests again."""
        return await self.request(
            "POST", f"/v1/presentations/{quote(presentation_id, safe='')}:batchUpdate", json=body
        )
