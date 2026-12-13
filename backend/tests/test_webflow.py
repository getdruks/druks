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

API = "https://api.webflow.com/v2"
TOKEN = "secret-webflow-site-token"
ITEMS = f"{API}/collections/580e63fc8c9a982ac9b8b745/items"
FRENCH = "653fd9af6a07fc9cfd7a5e5d"
SITE = {
    "id": "42e63e98c9a982ac9b8b741",
    "workspaceId": "42e63fc8c9a982ac9b8b744",
    "displayName": "Heart of Gold",
    "shortName": "heart-of-gold",
}
COLLECTION = {
    "id": "580e63fc8c9a982ac9b8b745",
    "displayName": "Posts",
    "singularName": "Post",
    "slug": "posts",
}
ITEM = {
    "id": "66f6ed9576ddacf3149d5eab",
    "cmsLocaleId": FRENCH,
    "lastPublished": None,
    "isDraft": True,
    "isArchived": False,
    "fieldData": {"name": "Mostly Harmless", "slug": "mostly-harmless"},
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: blog
workflows:
  - name: list_posts
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s "https://api.webflow.com/v2/collections/580e63fc8c9a982ac9b8b745/items" \\
            -H "Authorization: Bearer $WEBFLOW_API_KEY"
        secrets: [webflow.api_key]
"""


def listed(*items, offset: int = 0) -> httpx.Response:
    """One page of the 201 staged items of a collection."""
    return httpx.Response(
        200,
        json={"items": list(items), "pagination": {"limit": 100, "offset": offset, "total": 201}},
    )


def refused(status: int, code: str, message: str, *details: dict) -> httpx.Response:
    """A refusal of Webflow, with its code, its message and the details of each refused value."""
    error = {"message": message, "code": code, "externalReference": None, "details": list(details)}
    return httpx.Response(status, json=error)


@pytest.fixture
def webflow(declared_services):
    # No app of the suite uses Webflow, so only the tests that need it declare it.
    module = import_module("druks.services.webflow")
    service_registry.register(module.Webflow)
    return module


@pytest.fixture
def webflow_api(monkeypatch):
    """Webflow: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(webflow, monkeypatch):
    card = SimpleNamespace(identity={"sites": "Heart of Gold"}, secrets={"api_key": TOKEN})
    monkeypatch.setattr(webflow.Webflow, "get", AsyncMock(return_value=card))
    return await webflow.Webflow.get_client()


async def test_the_card_names_the_site_of_the_token(webflow, webflow_api):
    webflow_api.answers = [httpx.Response(200, json={"sites": [SITE]})]

    assert await webflow.Webflow.verify(webflow.Webflow.settings_model(api_key=TOKEN)) == {
        "sites": "Heart of Gold"
    }

    [request] = webflow_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/sites")
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"


async def test_the_card_refuses_a_token_that_webflow_does_not_accept(webflow, webflow_api):
    webflow_api.answers = [refused(401, "not_authorized", "Request not authorized")]

    with pytest.raises(ServiceConnectError) as raised:
        await webflow.Webflow.verify(webflow.Webflow.settings_model(api_key=TOKEN))

    assert str(raised.value) == (
        f"Webflow answered GET {API}/sites with HTTP 401: not_authorized: Request not authorized"
    )


async def test_the_card_refuses_a_token_when_webflow_gives_no_answer(webflow, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await webflow.Webflow.verify(webflow.Webflow.settings_model(api_key=TOKEN))

    assert str(raised.value) == "Druks could not reach Webflow. Try again."
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_webflow_its_json_with_the_token(client, webflow_api):
    create = {
        "items": [
            {
                "cmsLocaleIds": [FRENCH],
                "isDraft": True,
                "fieldData": {
                    "name": "Mostly Harmless",
                    "slug": "mostly-harmless",
                    "author": "63764ec7981aa0138e99abc",
                    "tags": ["63764ec7981aa0138e99abd", "63764ec7981aa0138e99abe"],
                },
            }
        ]
    }
    update = {
        "items": [
            {
                "id": ITEM["id"],
                "cmsLocaleId": FRENCH,
                "isArchived": False,
                "fieldData": {"name": "Globalement inoffensive"},
            }
        ]
    }
    publish = {"items": [{"id": ITEM["id"], "cmsLocaleIds": [FRENCH]}]}
    schema = {**COLLECTION, "fields": [{"slug": "author", "type": "Reference"}]}
    published = {"publishedItemIds": [ITEM["id"]], "errors": []}
    webflow_api.answers = [
        httpx.Response(200, json={"sites": [SITE]}),
        httpx.Response(200, json=SITE),
        httpx.Response(200, json={"collections": [COLLECTION]}),
        httpx.Response(200, json=schema),
        httpx.Response(200, json=ITEM),
        httpx.Response(202, json={"items": [ITEM]}),
        httpx.Response(200, json={"items": [ITEM]}),
        httpx.Response(202, json=published),
    ]

    assert await client.list_sites() == [SITE]
    assert await client.get_site(SITE["id"]) == SITE
    assert await client.list_collections(SITE["id"]) == [COLLECTION]
    assert await client.get_collection(COLLECTION["id"]) == schema
    assert await client.get_item(COLLECTION["id"], ITEM["id"], {"cmsLocaleId": FRENCH}) == ITEM
    assert await client.create_items(COLLECTION["id"], create) == {"items": [ITEM]}
    assert await client.update_items(COLLECTION["id"], update) == {"items": [ITEM]}
    assert await client.publish_items(COLLECTION["id"], publish) == published

    assert [(request.method, request.url) for request in webflow_api.requests] == [
        ("GET", httpx.URL(f"{API}/sites")),
        ("GET", httpx.URL(f"{API}/sites/{SITE['id']}")),
        ("GET", httpx.URL(f"{API}/sites/{SITE['id']}/collections")),
        ("GET", httpx.URL(f"{API}/collections/{COLLECTION['id']}")),
        ("GET", httpx.URL(f"{ITEMS}/{ITEM['id']}", params={"cmsLocaleId": FRENCH})),
        ("POST", httpx.URL(f"{ITEMS}/insert")),
        ("PATCH", httpx.URL(ITEMS)),
        ("POST", httpx.URL(f"{ITEMS}/publish")),
    ]
    assert {request.headers["Authorization"] for request in webflow_api.requests} == {
        f"Bearer {TOKEN}"
    }
    written = webflow_api.requests[5:]
    assert [json.loads(request.content) for request in written] == [create, update, publish]


async def test_a_list_of_items_reads_pages_until_a_page_holds_fewer_than_100(client, webflow_api):
    first = [{**ITEM, "id": f"item-{number}"} for number in range(100)]
    webflow_api.answers = [listed(*first, offset=100), listed(ITEM, offset=200)]
    params = {"cmsLocaleId": FRENCH, "offset": 100}

    assert await client.list_items(COLLECTION["id"], params) == [*first, ITEM]

    assert [request.url for request in webflow_api.requests] == [
        httpx.URL(ITEMS, params={"cmsLocaleId": FRENCH, "offset": 100, "limit": 100}),
        httpx.URL(ITEMS, params={"cmsLocaleId": FRENCH, "offset": 200, "limit": 100}),
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(
                400,
                "validation_error",
                "Validation Error",
                {
                    "param": "categories",
                    "description": "Field not described in schema: undefined",
                },
            ),
            'HTTP 400: validation_error: Validation Error [{"param": "categories", '
            '"description": "Field not described in schema: undefined"}]',
        ),
        (
            refused(429, "too_many_requests", "Too Many Requests"),
            "HTTP 429: too_many_requests: Too Many Requests",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["field not in the schema", "rate limit", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_webflow(
    webflow, client, webflow_api, answer, reason
):
    webflow_api.answers = [answer]

    with pytest.raises(webflow.WebflowError) as raised:
        await client.create_items(COLLECTION["id"], {"items": [{"fieldData": {"name": "A"}}]})

    assert str(raised.value) == f"Webflow answered POST {ITEMS}/insert with {reason}"


def test_a_step_of_an_app_file_takes_the_token_of_webflow(webflow, tmp_path):
    app_file = tmp_path / "blog.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
