from urllib.parse import quote

from druks.services.microsoft import MicrosoftClient


def channel_path(team_id: str, channel_id: str) -> str:
    """The path of the channel ``channel_id`` of the team ``team_id``."""
    return f"/v1.0/teams/{quote(team_id, safe='')}/channels/{quote(channel_id, safe='')}"


class MicrosoftTeamsClient(MicrosoftClient):
    """The channel calls of Microsoft Graph, as the signed-in person. Each sends Graph's JSON
    as it is, and returns Graph's answer. Graph takes no idempotency key, so a post that runs
    again posts again."""

    async def list_joined_teams(self) -> dict:
        return await self.request("GET", "/v1.0/me/joinedTeams")

    async def list_channels(self, team_id: str) -> dict:
        return await self.request("GET", f"/v1.0/teams/{quote(team_id, safe='')}/channels")

    async def list_messages(
        self, team_id: str, channel_id: str, params: dict | None = None
    ) -> dict:
        """One page of the messages of ``channel_id``. ``params`` are Graph's query
        parameters, such as ``{"$top": 50, "$expand": "replies"}``."""
        return await self.request(
            "GET", f"{channel_path(team_id, channel_id)}/messages", params=params
        )

    async def get_message(self, team_id: str, channel_id: str, message_id: str) -> dict:
        return await self.request(
            "GET", f"{channel_path(team_id, channel_id)}/messages/{quote(message_id, safe='')}"
        )

    async def list_replies(self, team_id: str, channel_id: str, message_id: str) -> list[dict]:
        """Every reply to ``message_id``. Graph gives 50 replies at most on a page, so the
        method reads every page."""
        path = f"{channel_path(team_id, channel_id)}/messages/{quote(message_id, safe='')}/replies"
        page = await self.request("GET", path, params={"$top": 50})
        replies = page["value"]
        while next_link := page.get("@odata.nextLink"):
            page = await self.get_next_page(next_link)
            replies += page["value"]
        return replies

    async def send_message(self, team_id: str, channel_id: str, body: dict) -> dict:
        return await self.request(
            "POST", f"{channel_path(team_id, channel_id)}/messages", json=body
        )

    async def send_reply(self, team_id: str, channel_id: str, message_id: str, body: dict) -> dict:
        path = f"{channel_path(team_id, channel_id)}/messages/{quote(message_id, safe='')}/replies"
        return await self.request("POST", path, json=body)
