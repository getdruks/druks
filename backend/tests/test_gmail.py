import io
import json
import sys
import urllib.request
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml
from druks.apps import loader
from druks.manifests.check import check_manifests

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
