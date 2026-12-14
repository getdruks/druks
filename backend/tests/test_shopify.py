import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import OauthExchangeError
from pydantic import ValidationError

GRAPHQL = "https://acme.myshopify.com/admin/api/2026-10/graphql.json"
TOKEN = "secret-shopify-access-token"
PRODUCT = {
    "id": "gid://shopify/Product/108828309",
    "title": "Trail mug",
    "handle": "trail-mug",
    "status": "ACTIVE",
    "tags": ["mug"],
    "descriptionHtml": "<p>Enamel, 350 ml.</p>",
    "updatedAt": "2026-12-11T09:30:00Z",
}
ORDER = {
    "id": "gid://shopify/Order/469306983",
    "name": "#1001",
    "processedAt": "2026-12-12T14:05:00Z",
    "displayFinancialStatus": "PAID",
    "displayFulfillmentStatus": "UNFULFILLED",
    "totalPriceSet": {"shopMoney": {"amount": "24.0", "currencyCode": "EUR"}},
}
INVALID_TOKEN = "[API] Invalid API key or access token (unrecognized login or wrong password)"
PLAN = "This shop's plan does not have access to this feature"
MISSING = "Required parameter missing or invalid"
THROTTLED = {"errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}]}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: catalog
workflows:
  - name: read_shop
    runs: {onDemand: true}
    steps:
      - name: read
        run: |
          curl -s https://acme.myshopify.com/admin/api/2026-10/graphql.json \\
            -H "x-shopify-access-token: $SHOPIFY_ACCESS_TOKEN" \\
            -H "Content-Type: application/json" \\
            -d '{"query": "{ shop { name } }"}'
        secrets: [shopify.access_token]
"""


def page(key: str, *nodes, end_cursor: str = "") -> httpx.Response:
    """One page of a connection of Shopify. A page with a next page names ``end_cursor``."""
    connection = {
        "nodes": list(nodes),
        "pageInfo": {"hasNextPage": bool(end_cursor), "endCursor": end_cursor or None},
    }
    return httpx.Response(200, json={"data": {key: connection}})


@pytest.fixture
def shopify(declared_services):
    # No app of the suite uses Shopify, so only the tests that need it declare it.
    module = import_module("druks.services.shopify")
    service_registry.register(module.Shopify)
    return module


@pytest.fixture
def shopify_api(monkeypatch):
    """Shopify: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def card(shopify, monkeypatch):
    row = SimpleNamespace(identity={"shop": "acme", "client_id": "druks"})
    monkeypatch.setattr(shopify.Shopify, "get", AsyncMock(return_value=row))
    return row


@pytest.fixture
async def client(shopify, card, monkeypatch):
    monkeypatch.setattr(shopify.Shopify, "get_access_token", AsyncMock(return_value=TOKEN))
    return await shopify.Shopify.get_client()


@pytest.mark.parametrize(
    "shop",
    ["https://acme.myshopify.com", "acme.myshopify.com", "acme.example#", "acme:443"],
    ids=["address", "host", "other host", "port"],
)
def test_the_card_takes_only_the_first_part_of_a_myshopify_address(shopify, shop):
    with pytest.raises(ValidationError, match="The shop must be only the first part"):
        shopify.Shopify.settings_model(shop=shop, client_id="druks", client_secret="secret")


async def test_the_install_opens_the_authorization_page_of_the_store(shopify, card):
    assert await shopify.Shopify.Authentication.get_install_endpoint() == (
        "https://acme.myshopify.com/admin/oauth/authorize"
    )


async def test_the_install_keeps_the_name_of_the_store(shopify, card, shopify_api):
    shopify_api.answers = [httpx.Response(200, json={"data": {"shop": {"name": "Acme Outdoor"}}})]

    await shopify.Shopify.Authentication.complete_install({"access_token": TOKEN})

    assert card.identity == {"shop": "acme", "client_id": "druks", "shop_name": "Acme Outdoor"}
    [request] = shopify_api.requests
    assert (request.method, str(request.url)) == ("POST", GRAPHQL)
    assert request.headers["x-shopify-access-token"] == TOKEN


async def test_the_install_fails_when_shopify_refuses_the_access_token(shopify, card, shopify_api):
    shopify_api.answers = [httpx.Response(401, json={"errors": INVALID_TOKEN})]

    with pytest.raises(OauthExchangeError) as raised:
        await shopify.Shopify.Authentication.complete_install({"access_token": TOKEN})

    assert str(raised.value) == (
        f"OAuth exchange for 'shopify' failed: Shopify answered POST {GRAPHQL} with HTTP 401: "
        f"{INVALID_TOKEN}. Connect it again."
    )


async def test_the_install_fails_when_shopify_gives_no_answer(shopify, card, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(OauthExchangeError) as raised:
        await shopify.Shopify.Authentication.complete_install({"access_token": TOKEN})

    assert str(raised.value) == (
        "OAuth exchange for 'shopify' failed: Druks could not reach Shopify. Connect it again."
    )
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


def test_a_refresh_token_that_shopify_no_longer_takes_ends_the_grant(shopify):
    answer = httpx.Response(401, json={"error": "invalid_request"})

    assert shopify.Shopify.Authentication.is_grant_revoked(answer)


async def test_each_call_sends_shopify_its_graphql_with_the_access_token(client, shopify_api):
    product = {"id": PRODUCT["id"], "tags": ["mug", "sale"]}
    updated = {**PRODUCT, "tags": ["mug", "sale"]}
    payload = {"productUpdate": {"product": updated, "userErrors": []}}
    shop = {"shop": {"name": "Acme Outdoor"}}
    shopify_api.answers = [
        page("products", PRODUCT),
        page("orders", ORDER),
        httpx.Response(200, json={"data": payload}),
        httpx.Response(200, json={"data": shop}),
    ]

    assert await client.list_products("tag:mug") == [PRODUCT]
    assert await client.list_orders() == [ORDER]
    assert await client.update_product(product) == updated
    assert await client.query("{ shop { name } }") == shop

    assert {(request.method, str(request.url)) for request in shopify_api.requests} == {
        ("POST", GRAPHQL)
    }
    assert {request.headers["x-shopify-access-token"] for request in shopify_api.requests} == {
        TOKEN
    }
    assert [json.loads(request.content)["variables"] for request in shopify_api.requests] == [
        {"query": "tag:mug"},
        {"query": None},
        {"product": product},
        {},
    ]


async def test_a_list_asks_for_the_page_after_each_cursor(client, shopify_api):
    older = {**ORDER, "id": "gid://shopify/Order/469306982", "name": "#1000"}
    cursor = "eyJsYXN0X2lkIjo0NjkzMDY5ODMsImxhc3RfdmFsdWUiOiIyMDI2LTEyLTEyIn0="
    shopify_api.answers = [page("orders", ORDER, end_cursor=cursor), page("orders", older)]

    assert await client.list_orders("created_at:>=2026-12-01") == [ORDER, older]

    assert [json.loads(request.content)["variables"] for request in shopify_api.requests] == [
        {"query": "created_at:>=2026-12-01"},
        {"query": "created_at:>=2026-12-01", "after": cursor},
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (httpx.Response(402, json={"errors": PLAN}), f"HTTP 402: {PLAN}"),
        (httpx.Response(400, json={"errors": {"query": MISSING}}), f"HTTP 400: query: {MISSING}"),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
        (httpx.Response(200, json=THROTTLED), "errors: Throttled"),
    ],
    ids=["shop plan", "unread parameter", "answer with no json", "cost throttle"],
)
async def test_a_refused_call_raises_the_error_of_shopify(
    shopify, client, shopify_api, answer, reason
):
    shopify_api.answers = [answer]

    with pytest.raises(shopify.ShopifyError) as raised:
        await client.list_products()

    assert str(raised.value) == f"Shopify answered POST {GRAPHQL} with {reason}"


async def test_an_update_that_shopify_refuses_raises_its_user_errors(shopify, client, shopify_api):
    errors = [
        {"field": ["title"], "message": "Title can't be blank"},
        {"field": None, "message": "Product could not be saved"},
    ]
    payload = {"productUpdate": {"product": None, "userErrors": errors}}
    shopify_api.answers = [httpx.Response(200, json={"data": payload})]

    with pytest.raises(shopify.ShopifyError) as raised:
        await client.update_product({"id": PRODUCT["id"], "title": ""})

    assert str(raised.value) == (
        "Shopify refused productUpdate: title: Title can't be blank; Product could not be saved"
    )


def test_a_step_of_an_app_file_takes_the_access_token_of_shopify(shopify, tmp_path):
    app_file = tmp_path / "catalog.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
