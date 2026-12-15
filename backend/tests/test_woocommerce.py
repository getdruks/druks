import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError
from pydantic import ValidationError

STORE = "shop.example.com"
API = f"https://{STORE}/wp-json/wc/v3"
CONSUMER_KEY = "ck_shop_key"
CONSUMER_SECRET = "cs_shop_secret"
# Basic of ck_shop_key:cs_shop_secret.
AUTHORIZATION = "Basic Y2tfc2hvcF9rZXk6Y3Nfc2hvcF9zZWNyZXQ="
ORDER = {"id": 727, "status": "processing", "total": "29.35"}
NEXT_ORDER = {"id": 726, "status": "processing", "total": "12.00"}
NOTE = {"id": 281, "note": "Packed and waiting for the courier.", "customer_note": False}
PRODUCT = {"id": 794, "name": "Hoodie", "type": "variable", "variations": [795, 796]}
PRODUCT_FIELDS = {"short_description": "Organic cotton.", "stock_quantity": 12}
VARIATION = {"id": 795, "sku": "WOO-HOODIE-BLUE", "manage_stock": True, "stock_quantity": 4}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: shop_desk
workflows:
  - name: open_orders
    runs: {onDemand: true}
    steps:
      - name: list
        run: |
          curl -s -u "$WOOCOMMERCE_CONSUMER_KEY:$WOOCOMMERCE_API_KEY" \\
            "https://$WOOCOMMERCE_STORE_DOMAIN/wp-json/wc/v3/orders?status=processing"
        secrets: [woocommerce.api_key]
"""


def refused(status: int, code: str, message: str) -> httpx.Response:
    """WooCommerce's error JSON."""
    return httpx.Response(
        status, json={"code": code, "message": message, "data": {"status": status}}
    )


def listed(items: list, pages: int) -> httpx.Response:
    """One page of a list that WooCommerce counts in ``pages`` pages."""
    return httpx.Response(200, json=items, headers={"X-WP-TotalPages": str(pages)})


@pytest.fixture
def woocommerce(declared_services):
    # No app of the suite uses WooCommerce, so only the tests that need it declare it.
    module = import_module("druks.services.woocommerce")
    service_registry.register(module.Woocommerce)
    return module


@pytest.fixture
def woocommerce_api(monkeypatch):
    """WooCommerce: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def settings(woocommerce):
    return woocommerce.Woocommerce.settings_model(
        store_domain=STORE, consumer_key=CONSUMER_KEY, api_key=CONSUMER_SECRET
    )


@pytest.fixture
def card():
    return SimpleNamespace(
        identity={"store_domain": STORE, "consumer_key": CONSUMER_KEY},
        secrets={"api_key": CONSUMER_SECRET},
    )


@pytest.fixture
async def client(woocommerce, card, monkeypatch):
    monkeypatch.setattr(woocommerce.Woocommerce, "get", AsyncMock(return_value=card))
    return await woocommerce.Woocommerce.get_client()


async def test_the_card_checks_the_key_with_one_order(woocommerce, settings, woocommerce_api):
    woocommerce_api.answers = [httpx.Response(200, json=[ORDER])]

    await woocommerce.Woocommerce.verify(settings)

    [request] = woocommerce_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(f"{API}/orders?per_page=1"))
    assert request.headers["Authorization"] == AUTHORIZATION


async def test_the_card_refuses_a_key_that_woocommerce_does_not_accept(
    woocommerce, settings, woocommerce_api
):
    woocommerce_api.answers = [
        refused(401, "woocommerce_rest_cannot_view", "Sorry, you cannot list resources.")
    ]

    with pytest.raises(ServiceConnectError) as raised:
        await woocommerce.Woocommerce.verify(settings)

    assert str(raised.value) == (
        f"WooCommerce answered GET {API}/orders with HTTP 401: woocommerce_rest_cannot_view: "
        "Sorry, you cannot list resources."
    )


@pytest.mark.parametrize(
    "store_domain",
    ["https://shop.example.com", "example.com/shop", "shop.example.com:8443"],
    ids=["address", "path", "port"],
)
def test_the_card_takes_only_a_host_name(woocommerce, store_domain):
    with pytest.raises(ValidationError, match="The store domain must be a host name"):
        woocommerce.Woocommerce.settings_model(
            store_domain=store_domain, consumer_key=CONSUMER_KEY, api_key=CONSUMER_SECRET
        )


def test_the_authorization_is_basic_of_the_consumer_key_and_secret(woocommerce, card):
    assert woocommerce.Woocommerce.Authentication.get_authorization(card) == AUTHORIZATION


async def test_each_call_sends_the_store_its_request_with_the_key(client, woocommerce_api):
    woocommerce_api.answers = [
        httpx.Response(200, json=ORDER),
        httpx.Response(201, json=NOTE),
        listed([PRODUCT], pages=1),
        httpx.Response(200, json=PRODUCT),
        httpx.Response(200, json=PRODUCT),
        listed([VARIATION], pages=1),
        httpx.Response(200, json=VARIATION),
    ]

    assert await client.get_order(727) == ORDER
    assert await client.create_private_note(727, NOTE["note"]) == NOTE
    assert await client.list_products({"sku": "WOO-HOODIE"}) == [PRODUCT]
    assert await client.get_product(794) == PRODUCT
    assert await client.update_product(794, PRODUCT_FIELDS) == PRODUCT
    assert await client.list_variations(794) == [VARIATION]
    assert await client.update_variation(794, 795, {"stock_quantity": 4}) == VARIATION

    assert [(request.method, request.url) for request in woocommerce_api.requests] == [
        ("GET", httpx.URL(f"{API}/orders/727")),
        ("POST", httpx.URL(f"{API}/orders/727/notes")),
        ("GET", httpx.URL(f"{API}/products?sku=WOO-HOODIE&per_page=100&page=1")),
        ("GET", httpx.URL(f"{API}/products/794")),
        ("PUT", httpx.URL(f"{API}/products/794")),
        ("GET", httpx.URL(f"{API}/products/794/variations?per_page=100&page=1")),
        ("PUT", httpx.URL(f"{API}/products/794/variations/795")),
    ]
    assert {request.headers["Authorization"] for request in woocommerce_api.requests} == {
        AUTHORIZATION
    }
    bodies = [
        json.loads(request.content) for request in woocommerce_api.requests if request.content
    ]
    assert bodies == [
        {"note": NOTE["note"], "customer_note": False},
        PRODUCT_FIELDS,
        {"stock_quantity": 4},
    ]


async def test_a_list_takes_each_page_that_woocommerce_counts(client, woocommerce_api):
    woocommerce_api.answers = [listed([ORDER], pages=2), listed([NEXT_ORDER], pages=2)]

    assert await client.list_orders({"status": "processing"}) == [ORDER, NEXT_ORDER]

    assert [request.url for request in woocommerce_api.requests] == [
        httpx.URL(f"{API}/orders?status=processing&per_page=100&page=1"),
        httpx.URL(f"{API}/orders?status=processing&per_page=100&page=2"),
    ]


async def test_an_empty_list_takes_one_request(client, woocommerce_api):
    woocommerce_api.answers = [listed([], pages=0)]

    assert await client.list_orders() == []
    assert len(woocommerce_api.requests) == 1


async def test_a_refused_call_raises_the_message_of_woocommerce(
    woocommerce, client, woocommerce_api
):
    woocommerce_api.answers = [
        refused(400, "rest_invalid_param", "Invalid parameter(s): stock_quantity")
    ]

    with pytest.raises(woocommerce.WoocommerceError) as raised:
        await client.update_product(794, {"stock_quantity": "twelve"})

    assert str(raised.value) == (
        f"WooCommerce answered PUT {API}/products/794 with HTTP 400: rest_invalid_param: "
        "Invalid parameter(s): stock_quantity"
    )


def test_a_step_of_an_app_file_takes_the_api_key_of_woocommerce(woocommerce, tmp_path):
    app_file = tmp_path / "shop_desk.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
