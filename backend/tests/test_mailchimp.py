import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError

API = "https://api.mailchimp.com/3.0"
KEY = "secret-mailchimp-key"
LIST_ID = "57afe96172"
CAMPAIGN_ID = "42694e9e57"
EMAIL = "Ana.Lima@Example.com"
# The MD5 hash of ana.lima@example.com, the email address in lower case.
MEMBER = f"{API}/lists/{LIST_ID}/members/c76377078850b0c7e72a02c99d721acb"
ANA = {
    "id": "c76377078850b0c7e72a02c99d721acb",
    "email_address": "ana.lima@example.com",
    "status": "unsubscribed",
    "list_id": LIST_ID,
    "merge_fields": {"FNAME": "Ana"},
}
NEWSLETTER = {"id": LIST_ID, "name": "Newsletter"}
CAMPAIGN = {"id": CAMPAIGN_ID, "type": "regular", "status": "save"}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: audiences
workflows:
  - name: list_audiences
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s "https://api.mailchimp.com/3.0/lists?count=1000" \\
            -H "Authorization: Bearer $MAILCHIMP_API_KEY"
        secrets: [mailchimp.api_key]
"""


def listed(*audiences) -> httpx.Response:
    """One page of the audiences of Mailchimp."""
    return httpx.Response(200, json={"lists": list(audiences)})


def refused(status: int, title: str, detail: str) -> httpx.Response:
    """Mailchimp's error JSON."""
    body = {
        "type": "/marketing/api-concepts/errors",
        "title": title,
        "status": status,
        "detail": detail,
        "instance": "3b4dcb40-0b6b-4820-bfaa-41267b3826ea",
    }
    return httpx.Response(status, json=body)


@pytest.fixture
def mailchimp(declared_services):
    # No app of the suite uses Mailchimp, so only the tests that need it declare it.
    module = import_module("druks.services.mailchimp")
    service_registry.register(module.Mailchimp)
    return module


@pytest.fixture
def mailchimp_api(monkeypatch):
    """Mailchimp: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(mailchimp, monkeypatch):
    card = SimpleNamespace(
        identity={"account_name": "Acme", "role": "manager"}, secrets={"api_key": KEY}
    )
    monkeypatch.setattr(mailchimp.Mailchimp, "get", AsyncMock(return_value=card))
    return await mailchimp.Mailchimp.get_client()


async def test_the_card_names_the_account_and_the_role_of_the_api_key(mailchimp, mailchimp_api):
    account = {
        "account_id": "8d3a3db4d97663a9074efcc16",
        "login_id": "71232914",
        "account_name": "Acme",
        "email": "ops@acme.example",
        "role": "manager",
        "total_subscribers": 1200,
    }
    mailchimp_api.answers = [httpx.Response(200, json=account)]

    assert await mailchimp.Mailchimp.verify(mailchimp.Mailchimp.settings_model(api_key=KEY)) == {
        "account_name": "Acme",
        "role": "manager",
    }

    [request] = mailchimp_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/")
    assert request.headers["Authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(401, "API Key Invalid", "Your API key may be invalid."),
            "HTTP 401: API Key Invalid: Your API key may be invalid.",
        ),
        (
            refused(403, "User Disabled", "This account has been deactivated."),
            "HTTP 403: User Disabled: This account has been deactivated.",
        ),
    ],
    ids=["invalid key", "deactivated account"],
)
async def test_the_card_refuses_a_key_that_mailchimp_does_not_accept(
    mailchimp, mailchimp_api, answer, reason
):
    mailchimp_api.answers = [answer]

    with pytest.raises(ServiceConnectError) as raised:
        await mailchimp.Mailchimp.verify(mailchimp.Mailchimp.settings_model(api_key=KEY))

    assert str(raised.value) == f"Mailchimp answered GET {API}/ with {reason}"


async def test_the_card_refuses_a_key_when_mailchimp_gives_no_answer(
    mailchimp, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await mailchimp.Mailchimp.verify(mailchimp.Mailchimp.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Mailchimp. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_mailchimp_its_json_with_the_api_key(client, mailchimp_api):
    fields = {"merge_fields": {"FNAME": "Ana"}}
    tags = {"tags": [{"name": "Lead", "status": "active"}, {"name": "Trial", "status": "inactive"}]}
    create = {
        "type": "regular",
        "recipients": {"list_id": LIST_ID},
        "settings": {
            "subject_line": "Spring news",
            "from_name": "Acme",
            "reply_to": "news@acme.example",
        },
    }
    update = {"settings": {"subject_line": "Spring news, part 2"}}
    content = {"html": "<p>Hello *|FNAME|*</p>"}
    mailchimp_api.answers = [
        listed(NEWSLETTER),
        httpx.Response(200, json=ANA),
        httpx.Response(200, json=ANA),
        httpx.Response(204),
        httpx.Response(200, json=CAMPAIGN),
        httpx.Response(200, json=CAMPAIGN),
        httpx.Response(200, json=content),
    ]

    assert await client.list_audiences({"fields": "lists.id,lists.name"}) == [NEWSLETTER]
    assert await client.get_member(LIST_ID, EMAIL) == ANA
    assert await client.upsert_member(LIST_ID, EMAIL, fields, status_if_new="subscribed") == ANA
    await client.set_member_tags(LIST_ID, EMAIL, tags)
    assert await client.create_campaign(create) == CAMPAIGN
    assert await client.update_campaign(CAMPAIGN_ID, update) == CAMPAIGN
    # An id from outside, such as a form, stays in its own segment of the path.
    assert await client.set_campaign_content(f"{CAMPAIGN_ID}/../1", content) == content

    assert [(request.method, request.url) for request in mailchimp_api.requests] == [
        (
            "GET",
            httpx.URL(
                f"{API}/lists",
                params={"fields": "lists.id,lists.name", "count": 1000, "offset": 0},
            ),
        ),
        ("GET", httpx.URL(MEMBER)),
        ("PUT", httpx.URL(MEMBER)),
        ("POST", httpx.URL(f"{MEMBER}/tags")),
        ("POST", httpx.URL(f"{API}/campaigns")),
        ("PATCH", httpx.URL(f"{API}/campaigns/{CAMPAIGN_ID}")),
        ("PUT", httpx.URL(f"{API}/campaigns/{CAMPAIGN_ID}%2F..%2F1/content")),
    ]
    assert {request.headers["Authorization"] for request in mailchimp_api.requests} == {
        f"Bearer {KEY}"
    }
    audiences, member, *written = mailchimp_api.requests
    assert not audiences.content and not member.content
    # The upsert sends no status, so a member that the audience holds keeps its status.
    assert [json.loads(request.content) for request in written] == [
        {**fields, "email_address": EMAIL, "status_if_new": "subscribed"},
        tags,
        create,
        update,
        content,
    ]


async def test_list_audiences_reads_pages_until_a_page_holds_fewer_than_1000_audiences(
    client, mailchimp_api
):
    audiences = [{"id": f"list-{number}", "name": f"Audience {number}"} for number in range(1001)]
    mailchimp_api.answers = [listed(*audiences[:1000]), listed(audiences[1000])]

    assert await client.list_audiences() == audiences

    assert [request.url for request in mailchimp_api.requests] == [
        httpx.URL(f"{API}/lists", params={"count": 1000, "offset": offset}) for offset in (0, 1000)
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(400, "Invalid Resource", "The resource submitted could not be validated."),
            "HTTP 400: Invalid Resource: The resource submitted could not be validated.",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["invalid content", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_mailchimp(
    mailchimp, client, mailchimp_api, answer, reason
):
    mailchimp_api.answers = [answer]

    with pytest.raises(mailchimp.MailchimpError) as raised:
        await client.set_campaign_content(CAMPAIGN_ID, {"html": "<p>Spring news"})

    assert str(raised.value) == (
        f"Mailchimp answered PUT {API}/campaigns/{CAMPAIGN_ID}/content with {reason}"
    )


def test_a_step_of_an_app_file_takes_the_api_key_of_mailchimp(mailchimp, tmp_path):
    app_file = tmp_path / "audiences.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
