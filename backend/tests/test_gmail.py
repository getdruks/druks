import io
import json
import random
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from druks.apps import loader
from druks.manifests.check import check_manifests
from druks.services import Connection
from druks.services.google import GoogleError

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


@pytest.fixture
def poll_inbox(monkeypatch, capsys):
    path = Path(__file__).parents[1] / "druks/services/gmail/watchers/gmail-inbox-arrivals.yaml"
    script = yaml.safe_load(path.read_text())["run"]
    monkeypatch.setenv("GMAIL", "mail-token")

    def poll(position, *pages):
        history = iter(pages)
        page_token = None

        def urlopen(request, timeout):
            nonlocal page_token
            assert timeout == 10
            assert request.get_header("Authorization") == "Bearer mail-token"
            url = urlsplit(request.full_url)
            assert url.hostname == "gmail.googleapis.com"
            path = url.path.removeprefix("/gmail/v1/users/me/")
            if path == "profile":
                answer = {"historyId": "100"}
            elif path == "history":
                query = {
                    "startHistoryId": [position["history_id"]],
                    "historyTypes": ["messageAdded"],
                    "labelId": ["INBOX"],
                    "maxResults": ["500"],
                }
                if page_token:
                    query["pageToken"] = [page_token]
                assert parse_qs(url.query) == query
                if position["history_id"] == "expired":
                    raise HTTPError(request.full_url, 404, "Expired", {}, None)
                answer = next(history)
                page_token = answer.get("nextPageToken")
            else:
                assert path.startswith("messages/")
                assert parse_qs(url.query) == {
                    "format": ["full"],
                    "fields": ["id,threadId,snippet,payload/headers"],
                }
                message_id = path.removeprefix("messages/")
                if message_id == "deleted":
                    raise HTTPError(request.full_url, 404, "Deleted", {}, None)
                headers = [
                    {"name": "fRom", "value": "Sender <Mail@Example.org>"},
                    {"name": "From", "value": "second@example.org"},
                    {"name": "SUBJECT", "value": "a" * 2001},
                    {"name": "Subject", "value": "Second"},
                ]
                answer = {
                    "id": message_id,
                    "threadId": "thread",
                    "snippet": "A &amp;amp; B",
                    "payload": {"headers": [] if message_id == "bare" else headers},
                }
            return io.BytesIO(json.dumps(answer).encode())

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"position": position})))
        exec(script, {})
        return json.loads(capsys.readouterr().out)

    return poll


def test_the_first_poll_starts_at_the_profile_history_id(poll_inbox):
    assert poll_inbox(None) == {"position": {"history_id": "100", "waiting": []}, "events": []}


def test_the_watcher_reads_each_new_message_once_in_history_order(poll_inbox):
    first = {
        "historyId": "102",
        "history": [{"messagesAdded": [{"message": {"id": "b"}}, {"message": {"id": "a"}}]}],
        "nextPageToken": "more+",
    }
    last = {
        "historyId": "105",
        "history": [
            {"id": "103", "messagesAdded": [{"message": {"id": "a"}}, {"message": {"id": "c"}}]},
            {"id": "104", "messages": [{"id": "other"}]},
        ],
    }
    result = poll_inbox({"history_id": "100", "waiting": ["b"]}, first, last)

    assert result["position"] == {"history_id": "105", "waiting": []}
    assert result["events"] == [
        {
            "message_id": message_id,
            "thread_id": "thread",
            "sender": "mail@example.org",
            "subject": "a" * 2000,
            "snippet": "A &amp; B",
        }
        for message_id in ["b", "a", "c"]
    ]


def test_the_next_poll_reads_the_messages_after_the_first_fifty(poll_inbox):
    message_ids = [str(number) for number in range(60)]
    added = [{"message": {"id": message_id}} for message_id in message_ids]
    page = {"historyId": "200", "history": [{"messagesAdded": added}]}
    first = poll_inbox({"history_id": "100", "waiting": []}, page)

    assert [event["message_id"] for event in first["events"]] == message_ids[:50]
    assert first["position"] == {"history_id": "200", "waiting": message_ids[50:]}

    second = poll_inbox(first["position"], {"historyId": "201"})
    assert [event["message_id"] for event in second["events"]] == message_ids[50:]
    assert second["position"] == {"history_id": "201", "waiting": []}


@pytest.mark.parametrize(
    "history_id, waiting, expected",
    [("90", ["deleted", "bare"], "95"), ("expired", ["bare"], "100")],
)
def test_the_watcher_reads_waiting_mail_after_a_404(poll_inbox, history_id, waiting, expected):
    result = poll_inbox({"history_id": history_id, "waiting": waiting}, {"historyId": "95"})

    assert result["position"] == {"history_id": expected, "waiting": []}
    [event] = result["events"]
    assert event["message_id"] == "bare"
    assert event["subject"] is None
    assert event["sender"] is None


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


def mail(message_id):
    return {
        "id": message_id,
        "threadId": f"thread-{message_id}",
        "snippet": f"Mail {message_id}",
        "payload": {"headers": [{"name": "From", "value": f"{message_id}@example.org"}]},
    }


def refusal(status, message):
    return {"error": {"code": status, "message": message}}


class Mailbox:
    def __init__(self, labels=None, page_size=100):
        self.labels = {"INBOX": "INBOX", "SPAM": "SPAM", **(labels or {})}
        self.messages = {}
        self.history = []
        self.history_id = 1000
        self.oldest_position = 1000
        self.page_size = page_size
        self.refusals = {}
        self.on_page = lambda: None

    def record(self, **changes):
        # Gmail numbers its history records in order, with gaps.
        self.history_id += 7
        self.history.append({"id": str(self.history_id), **changes})
        return str(self.history_id)

    def receive(self, *message_ids, label="INBOX"):
        self.messages.update({message_id: mail(message_id) for message_id in message_ids})
        return self.record(messagesAdded=[change(message_id, label) for message_id in message_ids])

    def delete(self, message_id):
        del self.messages[message_id]
        return self.record(messagesDeleted=[change(message_id)])

    def expire(self):
        self.oldest_position = self.history_id

    def answer(self, path, query):
        resource, _, message_id = path.partition("/")
        if resource in self.refusals:
            return self.refusals[resource], refusal(self.refusals[resource], "Refused.")
        if path == "profile":
            return 200, {"emailAddress": "person@example.org", "historyId": str(self.history_id)}
        if path == "labels":
            labels = [{"id": label_id, "name": name} for name, label_id in self.labels.items()]
            return 200, {"labels": labels}
        if path == "history":
            return self.list_history(query)
        if resource == "messages" and message_id in self.messages:
            return 200, self.messages[message_id]
        return 404, refusal(404, "Requested entity was not found.")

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
            status, answer = mailbox.answer(path, query)
        else:
            status, answer = 401, refusal(401, "Request had invalid authentication credentials.")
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
    mailbox.receive("spam", label="SPAM")
    mailbox.record(labelsAdded=[change("spam", "INBOX", labelIds=["INBOX"])])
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
    first.receive("receipt", label="Label_3")
    second.receive("receipt", label="Label_9")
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
    mailbox.receive("spam", label="SPAM")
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
        {"name": "From", "value": "second@example.org"},
        {"name": "To", "value": "Ann <Ann@Example.org>, team"},
        {"name": "To", "value": "second@example.org"},
        {"name": "CC", "value": '"Doe, Jane" <Jane@Example.org>, bob@example.org'},
        {"name": "SUBJECT", "value": "a" * 2001},
        {"name": "Subject", "value": "Second"},
    ]
    mailbox.messages = {
        "full": {
            "id": "full",
            "threadId": "thread-1",
            "snippet": "A &amp;amp; B",
            "payload": {"headers": headers},
        },
        "bare": {"id": "bare", "threadId": "thread-2"},
        "daemon": {
            "id": "daemon",
            "threadId": "thread-3",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Mail Daemon <daemon>"},
                    {"name": "To", "value": "ops@example.org"},
                    # The parenthesis of this Cc does not close.
                    {"name": "Cc", "value": "Bob (Sales <bob@example.org>"},
                ]
            },
        },
    }
    gmail = await sign_in(mailbox)

    assert await gmail.get_message("full") == {
        "message_id": "full",
        "thread_id": "thread-1",
        "sender": "mail@example.org",
        "recipients": ["ann@example.org", "jane@example.org", "bob@example.org"],
        "subject": "a" * 2000,
        "snippet": "A &amp; B",
    }
    blank = {"sender": None, "recipients": [], "subject": None, "snippet": None}
    assert await gmail.get_message("bare") == {
        "message_id": "bare",
        "thread_id": "thread-2",
        **blank,
    }
    assert await gmail.get_message("daemon") == {
        "message_id": "daemon",
        "thread_id": "thread-3",
        **blank,
        "recipients": ["ops@example.org"],
    }
    assert await gmail.get_message("deleted") is None
    fields = {"format": ["full"], "fields": ["id,threadId,snippet,payload/headers"]}
    assert [(path, query) for _, path, query in gmail_api.requests] == [
        (f"messages/{message_id}", fields) for message_id in ("full", "bare", "daemon", "deleted")
    ]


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
    assert [path for _, path, _ in gmail_api.requests if path.startswith("messages/")] == [
        "messages/b",
        "messages/a",
        "messages/deleted",
        "messages/c",
    ]


@pytest.mark.parametrize("seed", range(4))
async def test_successive_polls_give_each_new_mail_once_a_poll_and_miss_none(sign_in, seed):
    chance = random.Random(seed)
    mailbox = Mailbox(page_size=chance.randint(1, 5))
    mailbox.receive("old")
    gmail = await sign_in(mailbox)
    arrived = []
    seen = set()

    async def poll(position):
        position, mails = await gmail.list_new_messages(position)
        message_ids = [mail["message_id"] for mail in mails]
        assert len(set(message_ids)) == len(message_ids)
        assert set(message_ids) <= set(mailbox.messages)
        seen.update(message_ids)
        return position

    position = await poll(None)
    for _ in range(5):
        # Most rounds hold more than 50 changes, so most polls stop at the limit.
        for _ in range(chance.randint(10, 16)):
            new = [f"mail-{len(arrived) + number}" for number in range(chance.randint(1, 2))]
            gone = chance.sample(sorted(mailbox.messages), chance.randint(0, 1))
            arrived += new
            mailbox.messages.update({message_id: mail(message_id) for message_id in new})
            for message_id in gone:
                del mailbox.messages[message_id]
            again = chance.choices(arrived[-6:], k=chance.randint(0, 6))
            mailbox.record(
                messagesAdded=[change(message_id, "INBOX") for message_id in new + again],
                messagesDeleted=[change(message_id) for message_id in gone],
            )
        if chance.random() < 0.5:
            mailbox.receive(f"spam-{len(mailbox.history)}", label="SPAM")
        position = await poll(position)
    while position != str(mailbox.history_id):
        position = await poll(position)

    assert set(arrived) & set(mailbox.messages) <= seen <= set(arrived)


@pytest.mark.parametrize(("resource", "status"), [("history", 503), ("messages", 403)])
async def test_a_refusal_other_than_a_404_of_history_or_mail_raises_its_status(
    sign_in, resource, status
):
    mailbox = Mailbox()
    position = str(mailbox.history_id)
    mailbox.receive("a")
    mailbox.refusals[resource] = status
    gmail = await sign_in(mailbox)

    with pytest.raises(GoogleError) as raised:
        await gmail.list_new_messages(position)

    assert raised.value.status_code == status
