import base64
import json
import sys
import threading
from email import message_from_bytes, policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from druks.apps import loader
from druks.files import File
from druks.files.exceptions import FileTooLargeError
from druks.manifests.check import check_manifests
from druks.services import Connection

MAILBOX = """
apiVersion: druks/v1
kind: App
name: mailbox
records:
  - name: Mailbox
    fields: [{name: account, type: gmail, key: true}]
workflows:
  - name: list_drafts
    record: Mailbox
    runs: {onDemand: true}
    steps:
      - name: list
        run: "true"
        access: [gmail.read]
"""


def test_a_step_of_an_app_file_gives_a_gmail_sign_in_to_its_box(
    declared_services, monkeypatch, tmp_path
):
    # No app of the suite uses Gmail, so the test adds it as druks.toml does.
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    loader.register_enabled_services({"gmail"})
    app_file = tmp_path / "mailbox.yaml"
    app_file.write_text(MAILBOX)

    check_manifests([app_file])


HISTORY_KEYS = {
    "messageAdded": "messagesAdded",
    "messageDeleted": "messagesDeleted",
    "labelAdded": "labelsAdded",
    "labelRemoved": "labelsRemoved",
}


def change(message_id, *labels, **fields):
    message = {"id": message_id, "threadId": f"thread-{message_id}", "labelIds": list(labels)}
    return {"message": message, **fields}


def star(message_id):
    return change(message_id, "INBOX", labelIds=["STARRED"])


def mail(message_id, *labels):
    message = {
        "id": message_id,
        "threadId": f"thread-{message_id}",
        "snippet": f"Mail {message_id}",
        "payload": {"headers": [{"name": "From", "value": f"{message_id}@example.org"}]},
    }
    # Gmail gives no labelIds for a mail with no label.
    if labels:
        message["labelIds"] = list(labels)
    return message


def refusal(status, message):
    return {"error": {"code": status, "message": message}}


class Mailbox:
    def __init__(self, labels=None, page_size=100):
        self.labels = {"INBOX": "INBOX", "SPAM": "SPAM", **(labels or {})}
        self.messages = {}
        self.threads = {}
        self.signature = None
        self.sent = []
        self.history = []
        self.history_id = 1000
        self.oldest_position = 1000
        self.page_size = page_size
        self.on_page = lambda: None

    def record(self, **changes):
        # Gmail numbers its history records in order, with gaps.
        self.history_id += 7
        self.history.append({"id": str(self.history_id), **changes})
        return str(self.history_id)

    def receive(self, *message_ids, labels=("INBOX",)):
        self.messages.update({message_id: mail(message_id, *labels) for message_id in message_ids})
        changes = [change(message_id, *labels) for message_id in message_ids]
        return self.record(messagesAdded=changes)

    def delete(self, message_id):
        del self.messages[message_id]
        return self.record(messagesDeleted=[change(message_id)])

    def expire(self):
        self.oldest_position = self.history_id

    def answer(self, path, query):
        resource, _, message_id = path.partition("/")
        if path == "profile":
            return 200, {"emailAddress": "person@example.org", "historyId": str(self.history_id)}
        if path == "labels":
            labels = [{"id": label_id, "name": name} for name, label_id in self.labels.items()]
            return 200, {"labels": labels}
        if path == "history":
            return self.list_history(query)
        if resource == "messages" and message_id in self.messages:
            return 200, self.messages[message_id]
        if resource == "threads" and message_id in self.threads:
            return 200, {"messages": self.threads[message_id]}
        if path == "settings/sendAs":
            primary = {"sendAsEmail": "person@example.org", "isPrimary": True}
            if self.signature:
                primary["signature"] = self.signature
            return 200, {"sendAs": [{"sendAsEmail": "alias@example.org"}, primary]}
        return 404, refusal(404, "Requested entity was not found.")

    def send(self, message):
        self.sent.append(message)
        return 200, {"id": f"sent-{len(self.sent)}", "threadId": message.get("threadId", "new")}

    def list_history(self, query):
        start = int(query["startHistoryId"][0])
        if start < self.oldest_position:
            return 404, refusal(404, "Requested entity was not found.")
        keys = [HISTORY_KEYS[kind] for kind in query.get("historyTypes", HISTORY_KEYS)]
        [label_id] = query.get("labelId", [None])
        records = [
            record
            for record in self.history
            if int(record["id"]) > start
            and any(
                not label_id or label_id in each["message"]["labelIds"]
                for key in keys
                for each in record.get(key, [])
            )
        ]
        offset = int(query.get("pageToken", ["0"])[0])
        page = records[offset : offset + self.page_size]
        answer = {"historyId": str(self.history_id)}
        if page:
            answer["history"] = page
        if offset + self.page_size < len(records):
            answer["nextPageToken"] = str(offset + self.page_size)
        self.on_page()
        return 200, answer


class GmailApi(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlsplit(self.path)
        authorization = self.headers["Authorization"]
        path = url.path.removeprefix("/gmail/v1/users/me/")
        query = parse_qs(url.query)
        self.server.requests.append((authorization, path, query))
        mailbox = self.server.mailboxes.get(authorization)
        if mailbox:
            self.give(*mailbox.answer(path, query))
        else:
            self.give(401, refusal(401, "Request had invalid authentication credentials."))

    def do_POST(self) -> None:
        mailbox = self.server.mailboxes[self.headers["Authorization"]]
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.give(*mailbox.send(message))

    def give(self, status, answer) -> None:
        body = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def gmail_api():
    server = ThreadingHTTPServer(("127.0.0.1", 0), GmailApi)
    server.mailboxes = {}
    server.requests = []
    # shutdown() waits up to one poll interval.
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def sign_in(monkeypatch, declared_services, gmail_api):
    # No app of the suite uses Gmail, so only these tests declare it.
    service = import_module("druks.services.gmail").Gmail

    async def get_access_token(connection):
        return f"ya29.{connection.id}"

    monkeypatch.setattr(Connection, "get_access_token", get_access_token)

    async def sign_in(mailbox):
        row = SimpleNamespace(id=f"sign-in-{len(gmail_api.mailboxes) + 1}")
        gmail_api.mailboxes[f"Bearer ya29.{row.id}"] = mailbox
        client = await service.get_client(Connection(service, row))
        client.url = f"http://127.0.0.1:{gmail_api.server_port}"
        return client

    return sign_in


async def test_the_first_poll_gives_the_position_of_now_and_no_old_mail(gmail_api, sign_in):
    mailbox = Mailbox()
    mailbox.receive("old")
    gmail = await sign_in(mailbox)

    assert await gmail.list_new_messages(None) == (str(mailbox.history_id), [])
    assert gmail_api.requests == [("Bearer ya29.sign-in-1", "profile", {})]


async def test_list_changes_gives_the_changes_of_one_type_from_each_page(gmail_api, sign_in):
    mailbox = Mailbox(page_size=2)
    position = str(mailbox.history_id)
    mailbox.record(messagesAdded=[change("a", "INBOX")], labelsAdded=[star("a")])
    mailbox.record(labelsAdded=[star("b"), star("c")])
    mailbox.record(messagesAdded=[change("d", "INBOX")])
    mailbox.record(labelsRemoved=[star("b")], labelsAdded=[star("d")])
    mailbox.record(messagesDeleted=[change("c")], labelsAdded=[star("e")])
    mailbox.record(labelsAdded=[star("f")])
    mailbox.record(messagesAdded=[change("g", "INBOX")])
    gmail = await sign_in(mailbox)

    assert await gmail.list_changes(position, kind="labelAdded") == (
        str(mailbox.history_id),
        [star(message_id) for message_id in "abcdef"],
    )
    history = {"startHistoryId": [position], "historyTypes": ["labelAdded"]}
    assert [query for _, _, query in gmail_api.requests] == [
        history,
        {**history, "pageToken": ["2"]},
        {**history, "pageToken": ["4"]},
    ]


async def test_a_burst_over_the_limit_comes_in_whole_records_over_two_polls(sign_in):
    mailbox = Mailbox()
    position = str(mailbox.history_id)
    mailbox.receive("a", "b")
    burst = mailbox.receive("c", "d", "e")
    mailbox.receive("f")
    gmail = await sign_in(mailbox)

    position, changes = await gmail.list_changes(position, kind="messageAdded", limit=3)

    assert position == burst
    assert changes == [change(message_id, "INBOX") for message_id in "abcde"]
    assert await gmail.list_changes(position, kind="messageAdded", limit=3) == (
        str(mailbox.history_id),
        [change("f", "INBOX")],
    )


async def test_a_poll_with_no_new_mail_goes_on_to_the_position_of_gmail(sign_in):
    mailbox = Mailbox()
    position = str(mailbox.history_id)
    mailbox.receive("spam", labels=["SPAM"])
    mailbox.record(labelsAdded=[change("spam", "SPAM", labelIds=["STARRED"])])
    gmail = await sign_in(mailbox)

    assert await gmail.list_new_messages(position) == (str(mailbox.history_id), [])


async def test_history_that_gmail_drops_goes_on_from_now_with_the_changes_read(sign_in):
    mailbox = Mailbox(page_size=1)
    position = str(mailbox.history_id)
    mailbox.receive("a")
    mailbox.receive("b")
    mailbox.on_page = mailbox.expire
    gmail = await sign_in(mailbox)

    assert await gmail.list_changes(position, kind="messageAdded") == (
        str(mailbox.history_id),
        [change("a", "INBOX")],
    )


async def test_a_poll_that_reaches_the_limit_at_the_end_of_a_page_reads_no_next_page(sign_in):
    mailbox = Mailbox(page_size=2)
    position = str(mailbox.history_id)
    mailbox.receive("a")
    last_read = mailbox.receive("b")
    mailbox.receive("c")
    # Gmail drops the history after the first page, so a request for the second page
    # would go on from now, after c.
    mailbox.on_page = mailbox.expire
    gmail = await sign_in(mailbox)

    assert await gmail.list_changes(position, kind="messageAdded", limit=2) == (
        last_read,
        [change("a", "INBOX"), change("b", "INBOX")],
    )


async def test_a_label_name_filters_the_history_by_its_id_in_each_mailbox(gmail_api, sign_in):
    first = Mailbox(labels={"Receipts": "Label_3"})
    second = Mailbox(labels={"Receipts": "Label_9"})
    third = Mailbox()
    position = str(first.history_id)
    for mailbox in (first, second, third):
        mailbox.receive("news")
    first.receive("receipt", labels=["Label_3"])
    second.receive("receipt", labels=["Label_9"])
    clients = [await sign_in(mailbox) for mailbox in (first, second, third)]

    assert [
        await gmail.list_changes(position, kind="messageAdded", label="Receipts")
        for gmail in clients
    ] == [
        (str(first.history_id), [change("receipt", "Label_3")]),
        (str(second.history_id), [change("receipt", "Label_9")]),
        (str(third.history_id), []),
    ]
    history = {"startHistoryId": [position], "historyTypes": ["messageAdded"]}
    assert gmail_api.requests == [
        ("Bearer ya29.sign-in-1", "labels", {}),
        ("Bearer ya29.sign-in-1", "history", {**history, "labelId": ["Label_3"]}),
        ("Bearer ya29.sign-in-2", "labels", {}),
        ("Bearer ya29.sign-in-2", "history", {**history, "labelId": ["Label_9"]}),
        ("Bearer ya29.sign-in-3", "labels", {}),
        ("Bearer ya29.sign-in-3", "profile", {}),
    ]


async def test_an_empty_label_name_names_no_label(sign_in):
    mailbox = Mailbox()
    position = str(mailbox.history_id)
    mailbox.receive("spam", labels=["SPAM"])
    gmail = await sign_in(mailbox)

    assert await gmail.list_changes(position, kind="messageAdded", label="") == (
        str(mailbox.history_id),
        [],
    )


async def test_get_label_id_also_takes_the_id_of_a_label(sign_in):
    gmail = await sign_in(Mailbox(labels={"Receipts": "Label_3"}))

    assert await gmail.get_label_id("Label_3") == "Label_3"


async def test_get_message_gives_the_addresses_the_subject_and_the_snippet_of_a_mail(
    gmail_api, sign_in
):
    mailbox = Mailbox()
    headers = [
        {"name": "fRom", "value": "Sender <Mail@Example.org>"},
        {"name": "To", "value": "Ann <Ann@Example.org>"},
        {"name": "CC", "value": '"Doe, J" <Jane@Example.org>, Bob (Sales, EU) <bob@example.org>'},
        {"name": "SUBJECT", "value": "Invoice"},
    ]
    mailbox.messages = {
        "full": {
            "id": "full",
            "threadId": "thread-1",
            "snippet": "A &amp;amp; B",
            "payload": {"headers": headers},
        },
        "bare": {"id": "bare", "threadId": "thread-2"},
    }
    gmail = await sign_in(mailbox)

    assert await gmail.get_message("full") == {
        "message_id": "full",
        "thread_id": "thread-1",
        "sender": "mail@example.org",
        "recipients": ["ann@example.org", "jane@example.org", "bob@example.org"],
        "subject": "Invoice",
        "snippet": "A &amp; B",
        "body": None,
    }
    assert await gmail.get_message("bare") == {
        "message_id": "bare",
        "thread_id": "thread-2",
        "sender": None,
        "recipients": [],
        "subject": None,
        "snippet": None,
        "body": None,
    }
    assert not await gmail.get_message("deleted")
    fields = {"format": ["full"], "fields": ["id,threadId,labelIds,snippet,payload"]}
    assert [(path, query) for _, path, query in gmail_api.requests] == [
        (f"messages/{message_id}", fields) for message_id in ("full", "bare", "deleted")
    ]


def part(mime_type, text, charset="utf-8", **fields):
    """A part of a mail, with its content as Gmail encodes it, with no padding."""
    return {
        "mimeType": mime_type,
        "headers": [{"name": "Content-Type", "value": f'{mime_type}; charset="{charset}"'}],
        "body": {"data": base64.urlsafe_b64encode(text.encode(charset)).decode().rstrip("=")},
        **fields,
    }


def parts(mime_type, *inner_parts):
    return {"mimeType": mime_type, "body": {"size": 0}, "parts": list(inner_parts)}


HTML = """<html><head><style>p {color: red}</style></head><body>
<p>Hello <b>Ann</b>,</p><div>The invoice
  is   paid.</div>Thanks &amp; bye<br>Bo<script>track()</script></body></html>"""


@pytest.mark.parametrize(
    ("payload", "body"),
    [
        (part("text/plain", "Grüße, Ann", charset="iso-8859-1"), "Grüße, Ann"),
        (
            parts(
                "multipart/alternative",
                part("text/plain", "Hello Ann"),
                part("text/html", "<p>Hello <b>Ann</b></p>"),
            ),
            "Hello Ann",
        ),
        (
            parts(
                "multipart/mixed",
                parts("multipart/related", part("text/html", HTML)),
                part("text/plain", "An attachment", filename="notes.txt"),
            ),
            "Hello Ann,\nThe invoice is paid.\nThanks & bye\nBo",
        ),
    ],
)
async def test_get_message_gives_the_plain_text_of_a_mail_or_else_the_text_of_its_html(
    sign_in, payload, body
):
    mailbox = Mailbox()
    mailbox.messages = {"m": {"id": "m", "threadId": "thread-1", "payload": payload}}
    gmail = await sign_in(mailbox)

    assert (await gmail.get_message("m"))["body"] == body


async def test_list_new_messages_reads_each_new_mail_once_in_history_order(gmail_api, sign_in):
    mailbox = Mailbox(page_size=1)
    position = str(mailbox.history_id)
    mailbox.receive("b", "a")
    mailbox.receive("deleted")
    mailbox.receive("c")
    mailbox.record(messagesAdded=[change("a", "INBOX")])
    mailbox.delete("deleted")
    gmail = await sign_in(mailbox)

    position, mails = await gmail.list_new_messages(position)

    assert position == str(mailbox.history_id)
    assert [mail["message_id"] for mail in mails] == ["b", "a", "c"]
    assert all("body" not in mail for mail in mails)
    fields = {"format": ["full"], "fields": ["id,threadId,labelIds,snippet,payload/headers"]}
    assert [
        (path, query) for _, path, query in gmail_api.requests if path.startswith("messages/")
    ] == [(f"messages/{message_id}", fields) for message_id in ("b", "a", "deleted", "c")]


async def test_list_new_messages_gives_the_mail_that_the_mailbox_received(sign_in):
    mailbox = Mailbox()
    position = str(mailbox.history_id)
    mailbox.receive("inbox")
    mailbox.receive("labelled", labels=["Label_3"])
    mailbox.receive("archived", labels=[])
    for label in ("SENT", "DRAFT", "SPAM", "TRASH"):
        mailbox.receive(label.lower(), labels=[label])
    mailbox.receive("to-self", labels=["SENT", "INBOX"])
    gmail = await sign_in(mailbox)

    _, received = await gmail.list_new_messages(position)
    _, spam = await gmail.list_new_messages(position, label="SPAM")

    assert [mail["message_id"] for mail in received] == ["inbox", "labelled", "archived", "to-self"]
    assert [mail["message_id"] for mail in spam] == ["spam"]


def thread_mail(message_id, sender, recipient, sent_at, text, **headers):
    """A mail of a thread as Gmail gives it, with ``sent_at`` in milliseconds."""
    payload = part("text/plain", text)
    headers = {"From": sender, "To": recipient, **headers}
    payload["headers"] += [{"name": name, "value": value} for name, value in headers.items()]
    return {
        "id": message_id,
        "threadId": "thread-1",
        "internalDate": str(sent_at),
        "payload": payload,
    }


def read_sent(message):
    """The mail that ``message``, the body of a send request, holds in ``raw``."""
    return message_from_bytes(base64.urlsafe_b64decode(message["raw"]), policy=policy.default)


async def test_send_message_sends_a_new_mail_with_its_text_in_paragraphs_and_a_file(sign_in):
    mailbox = Mailbox()
    gmail = await sign_in(mailbox)
    plan = File(name="plan.pdf", content_type="application/pdf", content=b"%PDF-1")

    # A template of a manifest file can end a value with a line end.
    sent = await gmail.send_message(
        to="ann@example.org\n",
        subject="The plan\n",
        body="Hello Ann,\nthe plan is here.\n\nA & B agree.",
        cc=["bob@example.org", "eve@example.org\n", ""],
        attachment=plan,
    )

    assert sent == {"message_id": "sent-1", "thread_id": "new"}
    [message] = mailbox.sent
    assert "threadId" not in message
    mail = read_sent(message)
    assert (mail["To"], mail["Cc"], mail["Subject"], mail["In-Reply-To"]) == (
        "ann@example.org",
        "bob@example.org, eve@example.org",
        "The plan",
        None,
    )
    plain = mail.get_body(("plain",)).get_content()
    assert plain.splitlines() == ["Hello Ann,", "the plan is here.", "", "A & B agree."]
    assert mail.get_body(("html",)).get_content().strip() == (
        "<p>Hello Ann,<br>the plan is here.</p><p>A &amp; B agree.</p>"
    )
    [attachment] = mail.iter_attachments()
    assert (attachment.get_filename(), attachment.get_content_type()) == (
        "plan.pdf",
        "application/pdf",
    )
    assert attachment.get_content() == b"%PDF-1"


async def test_send_message_refuses_a_file_over_the_size_that_gmail_sends(sign_in):
    mailbox = Mailbox()
    gmail = await sign_in(mailbox)
    tour = File(name="tour.mp4", size=30_000_000, content_type="video/mp4")

    with pytest.raises(FileTooLargeError, match="tour.mp4 exceeds"):
        await gmail.send_message(
            to="ann@example.org", subject="The tour", body="Here.", attachment=tour
        )

    assert not mailbox.sent


async def test_send_message_replies_to_the_last_mail_of_a_thread_with_the_signature(
    gmail_api, sign_in
):
    # A mail program reads a message ID only when it is whole on its line.
    long_id = f"<{'2' * 80}@example.org>"
    mailbox = Mailbox()
    mailbox.signature = "<div><b>Ann Lee</b><br>Acme</div>"
    mailbox.threads = {
        "thread-1": [
            {"payload": {"headers": [{"name": "Message-ID", "value": "<1@example.org>"}]}},
            {
                "payload": {
                    "headers": [
                        {"name": "Message-Id", "value": long_id},
                        {"name": "References", "value": "<1@example.org>"},
                    ]
                }
            },
            {
                "labelIds": ["DRAFT"],
                "payload": {"headers": [{"name": "Message-ID", "value": "<draft@example.org>"}]},
            },
        ]
    }
    gmail = await sign_in(mailbox)

    sent = await gmail.send_message(
        to="bob@example.org",
        subject="Re: The plan",
        body="Thanks, Bob.",
        thread_id="thread-1",
        has_signature=True,
    )

    assert sent == {"message_id": "sent-1", "thread_id": "thread-1"}
    [message] = mailbox.sent
    assert message["threadId"] == "thread-1"
    raw = base64.urlsafe_b64decode(message["raw"]).decode()
    assert f"In-Reply-To: {long_id}\r\n" in raw
    assert f"References: <1@example.org> {long_id}\r\n" in raw
    mail = read_sent(message)
    plain = mail.get_body(("plain",)).get_content()
    assert plain.splitlines() == ["Thanks, Bob.", "", "Ann Lee", "Acme"]
    assert mail.get_body(("html",)).get_content().strip() == (
        "<p>Thanks, Bob.</p><div><b>Ann Lee</b><br>Acme</div>"
    )
    headers = {"format": ["metadata"], "metadataHeaders": ["Message-ID", "References"]}
    assert [(path, query) for _, path, query in gmail_api.requests] == [
        ("threads/thread-1", headers),
        ("settings/sendAs", {}),
    ]


async def test_get_thread_gives_the_mails_of_a_thread_oldest_first(gmail_api, sign_in):
    mailbox = Mailbox()
    mailbox.threads = {
        "thread-1": [
            thread_mail(
                "a",
                "Ann <Ann@Example.org>",
                "bob@example.org",
                1798106400000,
                "Hello Bob",
                Cc="eve@example.org",
                Subject="The plan",
            ),
            thread_mail(
                "b",
                "bob@example.org",
                "",
                1798110000000,
                "Thanks, Ann",
                Subject="Re: The plan",
            ),
            {
                **thread_mail("c", "ann@example.org", "", 1798113600000, "Not sent"),
                "labelIds": ["DRAFT"],
            },
        ]
    }
    gmail = await sign_in(mailbox)

    assert await gmail.get_thread("thread-1") == {
        "subject": "The plan",
        "last_sender": "bob@example.org",
        "body": (
            "### ann@example.org to bob@example.org, eve@example.org, 2026-12-24 10:00 UTC\n\n"
            "Hello Bob\n\n"
            "### bob@example.org, 2026-12-24 11:00 UTC\n\n"
            "Thanks, Ann"
        ),
    }
    assert not await gmail.get_thread("deleted")
    assert [(path, query) for _, path, query in gmail_api.requests] == [
        ("threads/thread-1", {"format": ["full"]}),
        ("threads/deleted", {"format": ["full"]}),
    ]
