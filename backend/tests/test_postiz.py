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
from pydantic import ValidationError

API_URL = "https://postiz.example.com/api"
API = f"{API_URL}/public/v1"
KEY = "1f0c9a4e7b2d8c3f5a6e9b0d4c7a2f1e8b3d6c9a"
LINKEDIN = {"id": "cm4ean69r0003w8w1cdomox9n", "identifier": "linkedin", "disabled": False}
MEDIA = {"id": "cm4m1a0b20001w8w1", "name": "launch.png", "path": f"{API_URL}/uploads/launch.png"}
POST = {
    "type": "schedule",
    "date": "2027-01-04T09:00:00.000Z",
    "shortLink": False,
    "tags": [],
    "posts": [
        {
            "integration": {"id": LINKEDIN["id"]},
            "value": [{"content": "We launch on Monday.", "image": [MEDIA]}],
            "settings": {"__type": "linkedin"},
        }
    ],
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: social
workflows:
  - name: list_channels
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s "$POSTIZ_API_URL/public/v1/integrations" -H "Authorization: $POSTIZ_API_KEY"
        secrets: [postiz.api_key]
"""


@pytest.fixture
def postiz(declared_services):
    # No app of the suite uses Postiz, so only the tests that need it declare it.
    module = import_module("druks.services.postiz")
    service_registry.register(module.Postiz)
    return module


@pytest.fixture
def postiz_api(monkeypatch):
    """Postiz: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def card(postiz, monkeypatch):
    card = SimpleNamespace(
        identity={"api_url": API_URL, "organization_name": "Acme"}, secrets={"api_key": KEY}
    )
    monkeypatch.setattr(postiz.Postiz, "get", AsyncMock(return_value=card))
    return card


@pytest.fixture
def settings(postiz):
    return postiz.Postiz.settings_model(api_url=API_URL, api_key=KEY)


def test_the_card_keeps_the_api_url_without_its_last_slash(postiz):
    settings = postiz.Postiz.settings_model(api_url=f" {API_URL}/ ", api_key=KEY)

    assert settings.api_url == API_URL


@pytest.mark.parametrize(
    "api_url",
    ["http://postiz.example.com/api", "postiz.example.com", "https://postiz.example.com/api?x=1"],
    ids=["http", "no scheme", "query"],
)
def test_the_card_takes_only_an_https_address(postiz, api_url):
    with pytest.raises(ValidationError, match="The API URL must be an https:// address"):
        postiz.Postiz.settings_model(api_url=api_url, api_key=KEY)


async def test_a_box_sends_the_key_only_to_the_host_of_the_api_url(postiz, card):
    assert await postiz.Postiz.get_host() == "postiz.example.com"


async def test_the_card_names_the_organization_of_the_key(postiz, settings, postiz_api):
    me = {"organization": {"id": "cm4org", "name": "Acme"}, "user": None}
    postiz_api.answers = [httpx.Response(200, json=me)]

    assert await postiz.Postiz.verify(settings) == {"organization_name": "Acme"}

    [request] = postiz_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/me")
    assert request.headers["Authorization"] == KEY


async def test_the_card_refuses_a_key_that_postiz_does_not_accept(postiz, settings, postiz_api):
    postiz_api.answers = [httpx.Response(401, json={"msg": "Invalid API key"})]

    with pytest.raises(ServiceConnectError) as raised:
        await postiz.Postiz.verify(settings)

    assert str(raised.value) == f"Postiz answered GET {API}/me with HTTP 401: Invalid API key"


async def test_the_card_refuses_a_key_when_postiz_gives_no_answer(
    postiz, settings, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await postiz.Postiz.verify(settings)

    assert str(raised.value) == "Druks could not reach Postiz. Try again."
    assert KEY not in caplog.text


async def test_each_call_sends_postiz_its_request_with_the_key(postiz, card, postiz_api):
    connect = {"url": "https://postiz.example.com/integrations/connect/7f3a"}
    created = [{"postId": "cm4post", "integration": LINKEDIN["id"]}]
    postiz_api.answers = [
        httpx.Response(200, json=[LINKEDIN]),
        httpx.Response(200, json=connect),
        httpx.Response(201, json=MEDIA),
        httpx.Response(201, json=created),
        httpx.Response(200, json={"posts": [{"id": "cm4post", "group": "g1"}]}),
        httpx.Response(200, json={}),
    ]
    client = await postiz.Postiz.get_client()

    assert await client.list_integrations() == [LINKEDIN]
    assert (
        await client.create_connect_link("linkedin", "https://acme.example/done") == connect["url"]
    )
    assert await client.upload("launch.png", b"\x89PNG") == MEDIA
    assert await client.create_post(POST) == created
    assert await client.list_posts("2027-01-04T00:00:00Z", "2027-01-11T00:00:00Z") == [
        {"id": "cm4post", "group": "g1"}
    ]
    await client.delete_post("cm4post")

    assert [(request.method, request.url) for request in postiz_api.requests] == [
        ("GET", httpx.URL(f"{API}/integrations")),
        ("POST", httpx.URL(f"{API}/integrations/connect")),
        ("POST", httpx.URL(f"{API}/upload")),
        ("POST", httpx.URL(f"{API}/posts")),
        (
            "GET",
            httpx.URL(
                f"{API}/posts",
                params={"startDate": "2027-01-04T00:00:00Z", "endDate": "2027-01-11T00:00:00Z"},
            ),
        ),
        ("DELETE", httpx.URL(f"{API}/posts/cm4post")),
    ]
    assert {request.headers["Authorization"] for request in postiz_api.requests} == {KEY}
    assert json.loads(postiz_api.requests[1].content) == {
        "integration": "linkedin",
        "redirectUrl": "https://acme.example/done",
    }
    assert json.loads(postiz_api.requests[3].content) == POST
    assert b'name="file"; filename="launch.png"' in postiz_api.requests[2].content


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(
                400,
                json={
                    "statusCode": 400,
                    "message": ["startDate must be a valid ISO 8601 date string"],
                    "error": "Bad Request",
                },
            ),
            "HTTP 400: startDate must be a valid ISO 8601 date string",
        ),
        (
            httpx.Response(
                400,
                json={
                    "statusCode": 400,
                    "provider": "x",
                    "name": "Acme on X",
                    "message": "post is too long, please fix it",
                },
            ),
            "HTTP 400: Acme on X: post is too long, please fix it",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["refused field", "refused post", "answer with no json"],
)
async def test_a_refused_call_raises_the_error_of_postiz(postiz, card, postiz_api, answer, reason):
    postiz_api.answers = [answer]
    client = await postiz.Postiz.get_client()

    with pytest.raises(postiz.PostizError) as raised:
        await client.list_posts("yesterday", "today")

    assert str(raised.value) == f"Postiz answered GET {API}/posts with {reason}"


def test_a_step_of_an_app_file_takes_the_key_of_postiz(postiz, tmp_path):
    app_file = tmp_path / "social.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
