import html
from email.utils import getaddresses, parseaddr

from druks.services.google import GoogleClient, GoogleError

MAILBOX = "/gmail/v1/users/me"
RECORD_KEYS = {
    "messageAdded": "messagesAdded",
    "messageDeleted": "messagesDeleted",
    "labelAdded": "labelsAdded",
    "labelRemoved": "labelsRemoved",
}


class GmailClient(GoogleClient):
    """The Gmail calls that follow one mailbox. A position is the ID of a history record."""

    async def list_changes(
        self, position: str | None, *, kind: str, label: str | None = None, limit: int = 50
    ) -> tuple[str, list[dict]]:
        """The position to go on from, and the changes of the history type ``kind`` since
        ``position``. The call reads whole records, so it can give more than ``limit``."""
        key = RECORD_KEYS[kind]
        if not position:
            return await self._get_history_id(), []
        query = {"startHistoryId": position, "historyTypes": kind}
        # ast-grep-ignore: rule-2 -- An empty name names no label; None reads every label.
        if label is not None:
            label_id = await self.get_label_id(label)
            if not label_id:
                return await self._get_history_id(), []
            query["labelId"] = label_id
        changes = []
        while True:
            try:
                page = await self.request("GET", f"{MAILBOX}/history", params=query)
            except GoogleError as error:
                if error.status_code == 404:
                    # Gmail keeps its history for about a week.
                    return await self._get_history_id(), changes
                raise
            for record in page.get("history", []):
                if len(changes) >= limit:
                    return position, changes
                changes += record.get(key, [])
                position = record["id"]
            if "nextPageToken" not in page:
                return page["historyId"], changes
            # A 404 for the next page would skip the records after position.
            if len(changes) >= limit:
                return position, changes
            query["pageToken"] = page["nextPageToken"]

    async def list_new_messages(
        self, position: str | None, *, label: str = "INBOX"
    ) -> tuple[str, list[dict]]:
        position, changes = await self.list_changes(position, kind="messageAdded", label=label)
        message_ids = dict.fromkeys(change["message"]["id"] for change in changes)
        mails = [await self.get_message(message_id) for message_id in message_ids]
        return position, [mail for mail in mails if mail]

    async def get_message(self, message_id: str) -> dict | None:
        """The headers and the snippet of a mail, or None when a person deleted it."""
        try:
            message = await self.request(
                "GET",
                f"{MAILBOX}/messages/{message_id}",
                # The metadata format does not promise the snippet.
                params={"format": "full", "fields": "id,threadId,snippet,payload/headers"},
            )
        except GoogleError as error:
            if error.status_code == 404:
                return None
            raise
        headers = {}
        for header in message.get("payload", {}).get("headers", []):
            headers.setdefault(header["name"].lower(), header["value"])
        sender = parseaddr(headers.get("from", ""))[1].lower()
        # When one of its values does not parse, getaddresses gives no address at all.
        recipients = getaddresses([headers.get("to", "")]) + getaddresses([headers.get("cc", "")])
        subject = headers.get("subject")
        snippet = message.get("snippet")
        return {
            "message_id": message["id"],
            "thread_id": message["threadId"],
            "sender": sender if "@" in sender else None,
            "recipients": [address.lower() for _, address in recipients if "@" in address],
            "subject": subject[:2000] if subject else None,
            "snippet": html.unescape(snippet) if snippet else None,
        }

    async def get_label_id(self, label: str) -> str | None:
        answer = await self.request("GET", f"{MAILBOX}/labels")
        for mailbox_label in answer["labels"]:
            if label in (mailbox_label["name"], mailbox_label["id"]):
                return mailbox_label["id"]

    async def _get_history_id(self) -> str:
        profile = await self.request("GET", f"{MAILBOX}/profile")
        return profile["historyId"]
