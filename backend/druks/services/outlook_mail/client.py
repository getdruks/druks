from urllib.parse import quote

from druks.services.microsoft import MicrosoftClient


class OutlookMailClient(MicrosoftClient):
    """The mail calls of Microsoft Graph. Each sends Graph's JSON as it is, and returns
    Graph's answer. Nothing sends mail but ``send_draft``."""

    async def list_messages(self, folder: str, params: dict | None = None) -> dict:
        """One page of the messages of ``folder``: its id, or a name that Graph knows, such
        as ``inbox``. ``params`` are Graph's query parameters, such as ``{"$top": 25}``."""
        return await self.request(
            "GET", f"/v1.0/me/mailFolders/{quote(folder, safe='')}/messages", params=params
        )

    async def get_message(self, message_id: str) -> dict:
        return await self.request("GET", f"/v1.0/me/messages/{quote(message_id, safe='')}")

    async def create_reply(self, message_id: str, body: dict) -> dict:
        """Make a draft that answers the sender of ``message_id``, and return it. It sends
        nothing."""
        return await self.request(
            "POST", f"/v1.0/me/messages/{quote(message_id, safe='')}/createReply", json=body
        )

    async def send_draft(self, draft_id: str) -> dict:
        return await self.request("POST", f"/v1.0/me/messages/{quote(draft_id, safe='')}/send")
