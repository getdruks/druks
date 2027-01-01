import base64
import html
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage, Message
from email.utils import getaddresses, parseaddr
from html.parser import HTMLParser

from druks.files import File
from druks.files.exceptions import FileTooLargeError
from druks.services.google import GoogleClient, GoogleError

MAILBOX = "/gmail/v1/users/me"
# The size of the files that Gmail sends with one mail.
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
RECORD_KEYS = {
    "messageAdded": "messagesAdded",
    "messageDeleted": "messagesDeleted",
    "labelAdded": "labelsAdded",
    "labelRemoved": "labelsRemoved",
}
# Gmail's history also lists a sent mail and each saved draft as a new message.
NOT_RECEIVED_LABELS = {"SENT", "DRAFT", "SPAM", "TRASH"}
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


def read_html(markup: str) -> str:
    """The text that the HTML ``markup`` shows."""
    parser = MailText()
    parser.feed(markup)
    parser.close()
    return parser.get_text()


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
        return read_html(read_part(html_part))


def read_mail(message: dict) -> dict:
    """The IDs, the addresses, the subject and the snippet of ``message``, a mail as Gmail
    gives it."""
    payload = message.get("payload", {})
    headers = {header["name"].lower(): header["value"] for header in payload.get("headers", [])}
    recipients = getaddresses([headers.get("to", ""), headers.get("cc", "")], strict=False)
    return {
        "message_id": message["id"],
        "thread_id": message["threadId"],
        "sender": parseaddr(headers.get("from", ""))[1].lower() or None,
        "recipients": [address.lower() for _, address in recipients if address],
        "subject": headers.get("subject"),
        "snippet": html.unescape(message.get("snippet", "")) or None,
    }


class GmailClient(GoogleClient):
    """The Gmail calls that follow one mailbox, read its mail and send mail from it. A
    position is the ID of a history record."""

    calls = ("list_changes", "list_new_messages", "get_message", "get_thread", "send_message")

    async def list_changes(
        self, position: str | None, *, kind: str, label: str | None = None, limit: int = 50
    ) -> tuple[str, list[dict]]:
        """The position to go on from, and the changes of the history type ``kind`` since
        ``position``. The call reads whole records, so it can give more than ``limit``."""
        key = RECORD_KEYS[kind]
        if not position:
            return await self._get_history_id(), []
        query = {"startHistoryId": position, "historyTypes": kind}
        # ast-grep-ignore: truthiness -- An empty name names no label; None reads every label.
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
        self, position: str | None, *, label: str | None = None
    ) -> tuple[str, list[dict]]:
        """The position to go on from, and the mail that arrived since ``position``: the mail
        under ``label``, or else each mail that the mailbox received."""
        position, changes = await self.list_changes(position, kind="messageAdded", label=label)
        message_ids = dict.fromkeys(change["message"]["id"] for change in changes)
        messages = [
            await self._get_message(message_id, has_body=False) for message_id in message_ids
        ]
        mails = []
        for message in filter(None, messages):
            label_ids = message.get("labelIds", [])
            # Gmail puts a mail that a person sends to their own address under SENT and INBOX.
            is_received = "INBOX" in label_ids or NOT_RECEIVED_LABELS.isdisjoint(label_ids)
            if label or is_received:
                mails.append(read_mail(message))
        return position, mails

    async def get_message(self, message_id: str, *, has_body: bool = True) -> dict | None:
        """The headers, the snippet and the text of a mail, or None when a person deleted it.
        The text is ``body``, as ``read_body`` reads it. With ``has_body=False``, Gmail
        sends only the headers and the snippet, and the mail has no ``body``."""
        message = await self._get_message(message_id, has_body=has_body)
        if message:
            mail = read_mail(message)
            if has_body:
                mail["body"] = read_body(message.get("payload", {}))
            return mail

    async def get_thread(self, thread_id: str) -> dict | None:
        """The ``subject`` of a thread, the sender of its last mail in ``last_sender``, and
        its mails in ``body``, oldest first: the sender, the recipients, the time and the
        text of each. None when a person deleted the thread."""
        try:
            thread = await self.request(
                "GET", f"{MAILBOX}/threads/{thread_id}", params={"format": "full"}
            )
        except GoogleError as error:
            if error.status_code == 404:
                return
            raise
        mails = []
        texts = []
        for message in thread["messages"]:
            # A draft of a reply is in the thread, and it is no mail yet.
            if "DRAFT" in message.get("labelIds", []):
                continue
            mail = read_mail(message)
            people = mail["sender"]
            if mail["recipients"]:
                people = f"{people} to {', '.join(mail['recipients'])}"
            sent_at = datetime.fromtimestamp(int(message["internalDate"]) / 1000, UTC)
            text = read_body(message.get("payload", {})) or ""
            texts.append(f"### {people}, {sent_at:%Y-%m-%d %H:%M} UTC\n\n{text}")
            mails.append(mail)
        return {
            "subject": mails[0]["subject"],
            "last_sender": mails[-1]["sender"],
            "body": "\n\n".join(texts),
        }

    async def send_message(
        self,
        to: str,
        subject: str,
        body: str,
        *,
        cc: list[str] | None = None,
        attachment: File | None = None,
        thread_id: str | None = None,
        has_signature: bool = False,
    ) -> dict:
        """Send a mail from the address of the sign-in, and give its ``message_id`` and
        its ``thread_id``. ``body`` is plain text, and an empty line starts a paragraph.
        With ``thread_id``, the mail is a reply to the last mail of that thread. With
        ``has_signature``, the mail ends with the signature that Gmail adds to a new mail
        from the address."""
        if attachment and attachment.size > MAX_ATTACHMENT_BYTES:
            raise FileTooLargeError(
                f"{attachment.name} exceeds the {MAX_ATTACHMENT_BYTES} bytes that Gmail "
                "sends with a mail. Pass a smaller file."
            )
        mail = EmailMessage()
        # A header is one line, and a template can end its value with a line end.
        mail["To"] = " ".join(to.split())
        mail["Subject"] = " ".join(subject.split())
        cc_addresses = [address.strip() for address in cc or [] if address.strip()]
        if cc_addresses:
            mail["Cc"] = ", ".join(cc_addresses)
        message = {}
        if thread_id:
            thread = await self.request(
                "GET",
                f"{MAILBOX}/threads/{thread_id}",
                params={"format": "metadata", "metadataHeaders": ["Message-ID", "References"]},
            )
            # A draft of a reply is in the thread, and it is no mail yet.
            sent_mails = [
                each for each in thread["messages"] if "DRAFT" not in each.get("labelIds", [])
            ]
            last_headers = {
                header["name"].lower(): header["value"]
                for header in sent_mails[-1]["payload"]["headers"]
            }
            # Gmail and each other mail program keep a reply in its thread by these headers.
            mail["In-Reply-To"] = last_headers["message-id"]
            mail["References"] = " ".join(
                filter(None, [last_headers.get("references"), last_headers["message-id"]])
            )
            message["threadId"] = thread_id
        paragraphs = [
            html.escape(paragraph).replace("\n", "<br>") for paragraph in body.split("\n\n")
        ]
        markup = "".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)
        if has_signature:
            settings = await self.request("GET", f"{MAILBOX}/settings/sendAs")
            [primary_sender] = [sender for sender in settings["sendAs"] if sender.get("isPrimary")]
            # Gmail keeps a signature as HTML.
            if primary_sender.get("signature"):
                body = f"{body}\n\n{read_html(primary_sender['signature'])}"
                markup += primary_sender["signature"]
        mail.set_content(body)
        mail.add_alternative(markup, subtype="html")
        if attachment:
            content = b"".join([chunk async for chunk in attachment.stream()])
            maintype, _, subtype = attachment.content_type.partition("/")
            mail.add_attachment(
                content, maintype=maintype, subtype=subtype, filename=attachment.name
            )
        # A long header folds at a space only: the default line length breaks a long
        # message ID into encoded words, and then no mail program reads it as an ID.
        mail_policy = policy.SMTP.clone(max_line_length=998)
        message["raw"] = base64.urlsafe_b64encode(mail.as_bytes(policy=mail_policy)).decode()
        sent_message = await self.request("POST", f"{MAILBOX}/messages/send", json=message)
        return {"message_id": sent_message["id"], "thread_id": sent_message["threadId"]}

    async def get_label_id(self, label: str) -> str | None:
        answer = await self.request("GET", f"{MAILBOX}/labels")
        for mailbox_label in answer["labels"]:
            if label in (mailbox_label["name"], mailbox_label["id"]):
                return mailbox_label["id"]

    async def _get_message(self, message_id: str, *, has_body: bool) -> dict | None:
        """A mail as Gmail gives it, with its labels, or None when a person deleted it."""
        # The metadata format does not promise the snippet, and a poll reads no body.
        if has_body:
            fields = "id,threadId,labelIds,snippet,payload"
        else:
            fields = "id,threadId,labelIds,snippet,payload/headers"
        try:
            return await self.request(
                "GET",
                f"{MAILBOX}/messages/{message_id}",
                params={"format": "full", "fields": fields},
            )
        except GoogleError as error:
            if error.status_code == 404:
                return
            raise

    async def _get_history_id(self) -> str:
        profile = await self.request("GET", f"{MAILBOX}/profile")
        return profile["historyId"]
