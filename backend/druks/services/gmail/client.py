import base64
import html
from email.message import Message
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser

from druks.services.google import GoogleClient, GoogleError

MAILBOX = "/gmail/v1/users/me"
RECORD_KEYS = {
    "messageAdded": "messagesAdded",
    "messageDeleted": "messagesDeleted",
    "labelAdded": "labelsAdded",
    "labelRemoved": "labelsRemoved",
}
# The elements of HTML whose text a mail does not show, and those that end a line.
HIDDEN_TAGS = {"script", "style", "title"}
LINE_TAGS = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}


class MailText(HTMLParser):
    """The text that the HTML of a mail shows, one line for each line of the mail."""

    def __init__(self) -> None:
        super().__init__()
        self.text = ""
        self.is_hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in HIDDEN_TAGS:
            self.is_hidden = True
        if tag == "br":
            self.text += "\n"

    def handle_endtag(self, tag):
        if tag in HIDDEN_TAGS:
            self.is_hidden = False
        if tag in LINE_TAGS:
            self.text += "\n"

    def handle_data(self, data):
        # HTML shows a line end of its source as a space.
        if not self.is_hidden:
            self.text += data.replace("\r", " ").replace("\n", " ")

    def get_text(self) -> str:
        """The text with no empty line, and with one space between two words."""
        lines = (" ".join(line.split()) for line in self.text.split("\n"))
        return "\n".join(line for line in lines if line)


def find_part(part: dict, mime_type: str) -> dict | None:
    """The first part of the type ``mime_type`` with content: ``part``, or a part inside
    it. An attachment does not count."""
    if (
        part.get("mimeType") == mime_type
        and part.get("body", {}).get("data")
        and not part.get("filename")
    ):
        return part
    for inner_part in part.get("parts", []):
        found_part = find_part(inner_part, mime_type)
        if found_part:
            return found_part


def read_part(part: dict) -> str:
    """The content of ``part`` as text, in the charset that its Content-Type names."""
    content_type = Message()
    for header in part.get("headers", []):
        if header["name"].lower() == "content-type":
            content_type["Content-Type"] = header["value"]
    # base64url can leave out its padding, and the decoder takes more padding than it needs.
    content = base64.urlsafe_b64decode(part["body"]["data"] + "==")
    try:
        return content.decode(content_type.get_content_charset("utf-8"), errors="replace")
    # A mail can name a charset that Python does not know.
    except LookupError:
        return content.decode("utf-8", errors="replace")


def read_body(payload: dict) -> str | None:
    """The text of the mail of ``payload``: its plain text, or else the text that its HTML
    shows. None when the mail has neither."""
    plain_part = find_part(payload, "text/plain")
    if plain_part:
        return read_part(plain_part)
    html_part = find_part(payload, "text/html")
    if html_part:
        parser = MailText()
        parser.feed(read_part(html_part))
        parser.close()
        return parser.get_text()


class GmailClient(GoogleClient):
    """The Gmail calls that follow one mailbox. A position is the ID of a history record."""

    calls = ("list_changes", "list_new_messages", "get_message")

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
        mails = [await self.get_message(message_id, has_body=False) for message_id in message_ids]
        return position, [mail for mail in mails if mail]

    async def get_message(self, message_id: str, *, has_body: bool = True) -> dict | None:
        """The headers, the snippet and the text of a mail, or None when a person deleted it.
        The text is ``body``, as ``read_body`` reads it. With ``has_body=False``, Gmail
        sends only the headers and the snippet, and the mail has no ``body``."""
        # The metadata format does not promise the snippet, and a poll reads no body.
        if has_body:
            fields = "id,threadId,snippet,payload"
        else:
            fields = "id,threadId,snippet,payload/headers"
        try:
            message = await self.request(
                "GET",
                f"{MAILBOX}/messages/{message_id}",
                params={"format": "full", "fields": fields},
            )
        except GoogleError as error:
            if error.status_code == 404:
                return None
            raise
        payload = message.get("payload", {})
        headers = {header["name"].lower(): header["value"] for header in payload.get("headers", [])}
        recipients = getaddresses([headers.get("to", ""), headers.get("cc", "")], strict=False)
        mail = {
            "message_id": message["id"],
            "thread_id": message["threadId"],
            "sender": parseaddr(headers.get("from", ""))[1].lower() or None,
            "recipients": [address.lower() for _, address in recipients if address],
            "subject": headers.get("subject"),
            "snippet": html.unescape(message.get("snippet", "")) or None,
        }
        if has_body:
            mail["body"] = read_body(payload)
        return mail

    async def get_label_id(self, label: str) -> str | None:
        answer = await self.request("GET", f"{MAILBOX}/labels")
        for mailbox_label in answer["labels"]:
            if label in (mailbox_label["name"], mailbox_label["id"]):
                return mailbox_label["id"]

    async def _get_history_id(self) -> str:
        profile = await self.request("GET", f"{MAILBOX}/profile")
        return profile["historyId"]
