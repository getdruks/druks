from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError
from pydantic import ValidationError

CLOUD_NAME = "acme"
API = f"https://api.cloudinary.com/v1_1/{CLOUD_NAME}"
API_KEY = "614335564976464"
API_SECRET = "secret-cloudinary-api-secret"
AUTHORIZATION = "Basic NjE0MzM1NTY0OTc2NDY0OnNlY3JldC1jbG91ZGluYXJ5LWFwaS1zZWNyZXQ="
ASSET_ID = "3515c6000a548515f1134043f9785c2f"
PHOTO = b"\xff\xd8\xff\xe0\x00\x10JFIF"
CLIP_URL = "https://videos.acme.test/mug.mp4"
ASSET = {
    "asset_id": ASSET_ID,
    "public_id": "products/mug",
    "version": 1719304854,
    "format": "jpg",
    "resource_type": "image",
    "type": "upload",
    "secure_url": "https://res.cloudinary.com/acme/image/upload/v1719304854/products/mug.jpg",
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: product_photos
workflows:
  - name: list_images
    runs: {onDemand: true}
    steps:
      - name: list_images
        run: |
          curl -s -u "user:$CLOUDINARY_API_KEY" \\
            "https://api.cloudinary.com/v1_1/acme/resources/image"
        secrets: [cloudinary.api_key]
"""


def refused(status: int, message: str) -> httpx.Response:
    """Cloudinary's error JSON."""
    return httpx.Response(status, json={"error": {"message": message}})


@pytest.fixture
def cloudinary(declared_services):
    # No app of the suite uses Cloudinary, so only the tests that need it declare it.
    module = import_module("druks.services.cloudinary")
    service_registry.register(module.Cloudinary)
    return module


@pytest.fixture
def cloudinary_api(monkeypatch):
    """Cloudinary: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def card():
    return SimpleNamespace(
        identity={
            "cloud_name": CLOUD_NAME,
            "cloudinary_api_key": API_KEY,
            "api_host": "api.cloudinary.com",
        },
        secrets={"api_key": API_SECRET},
    )


@pytest.fixture
async def client(cloudinary, card, monkeypatch):
    monkeypatch.setattr(cloudinary.Cloudinary, "get", AsyncMock(return_value=card))
    return await cloudinary.Cloudinary.get_client()


async def test_the_card_names_the_plan_of_the_product_environment(cloudinary, cloudinary_api):
    cloudinary_api.answers = [httpx.Response(200, json={"plan": "Free"})]
    settings = cloudinary.Cloudinary.settings_model(
        cloud_name=CLOUD_NAME,
        cloudinary_api_key=API_KEY,
        api_host="api-eu.cloudinary.com",
        api_key=API_SECRET,
    )

    assert await cloudinary.Cloudinary.verify(settings) == {"plan": "Free"}

    [request] = cloudinary_api.requests
    assert (request.method, request.url) == (
        "GET",
        httpx.URL(f"https://api-eu.cloudinary.com/v1_1/{CLOUD_NAME}/usage"),
    )
    assert request.headers["Authorization"] == AUTHORIZATION


async def test_the_card_refuses_a_key_that_cloudinary_does_not_accept(cloudinary, cloudinary_api):
    cloudinary_api.answers = [refused(401, f"Invalid api_key {API_KEY}")]
    settings = cloudinary.Cloudinary.settings_model(
        cloud_name=CLOUD_NAME, cloudinary_api_key=API_KEY, api_key=API_SECRET
    )

    with pytest.raises(ServiceConnectError) as raised:
        await cloudinary.Cloudinary.verify(settings)

    assert str(raised.value) == (
        f"Cloudinary answered GET {API}/usage with HTTP 401: Invalid api_key {API_KEY}"
    )


def test_the_card_refuses_a_host_that_is_not_an_api_host_of_cloudinary(cloudinary):
    with pytest.raises(ValidationError, match="The API host must be one of api.cloudinary.com"):
        cloudinary.Cloudinary.settings_model(
            cloud_name=CLOUD_NAME,
            cloudinary_api_key=API_KEY,
            api_host="https://api.cloudinary.com",
            api_key=API_SECRET,
        )


def test_the_card_authorizes_with_its_api_key_and_api_secret_as_basic_auth(cloudinary, card):
    assert cloudinary.Cloudinary.Authentication.get_authorization(card) == AUTHORIZATION


async def test_each_call_sends_cloudinary_the_asset_with_the_api_key(client, cloudinary_api):
    deleted = {"deleted": {"products/mug": "deleted"}, "partial": False}
    cloudinary_api.answers = [
        httpx.Response(200, json=ASSET),
        httpx.Response(200, json=ASSET),
        httpx.Response(200, json=ASSET),
        httpx.Response(200, json=deleted),
    ]

    assert await client.upload_file(PHOTO, params={"public_id": "products/mug"}) == ASSET
    assert await client.upload_url(CLIP_URL, "video") == ASSET
    assert await client.get_asset(ASSET_ID) == ASSET
    assert await client.delete_asset(ASSET_ID) == deleted

    assert [(request.method, request.url) for request in cloudinary_api.requests] == [
        ("POST", httpx.URL(f"{API}/image/upload")),
        ("POST", httpx.URL(f"{API}/video/upload")),
        ("GET", httpx.URL(f"{API}/resources/{ASSET_ID}")),
        ("DELETE", httpx.URL(f"{API}/resources")),
    ]
    assert {request.headers["Authorization"] for request in cloudinary_api.requests} == {
        AUTHORIZATION
    }
    by_file, by_url, _, delete = cloudinary_api.requests
    assert b'name="public_id"\r\n\r\nproducts/mug\r\n' in by_file.content
    assert b'name="file"; filename="upload"' in by_file.content
    assert PHOTO in by_file.content
    assert parse_qs(by_url.content.decode()) == {"file": [CLIP_URL]}
    assert parse_qs(delete.content.decode()) == {"asset_ids[]": [ASSET_ID]}


def test_a_delivery_url_puts_the_transformation_before_the_version(client):
    assert client.get_delivery_url(ASSET, "c_scale,w_300") == (
        "https://res.cloudinary.com/acme/image/upload/c_scale,w_300/v1719304854/products/mug.jpg"
    )
    chained = client.get_delivery_url(ASSET, "c_crop,w_400/c_scale,w_200")
    assert chained.endswith("/upload/c_crop,w_400/c_scale,w_200/v1719304854/products/mug.jpg")


@pytest.mark.parametrize(
    "transformation",
    ["c_scale,w_300?w=1", "c_scale,w_300#top", "c_scale//w_300", "../raw", "w_300 ", ""],
)
def test_a_delivery_url_refuses_a_transformation_that_cuts_the_path(client, transformation):
    with pytest.raises(ValueError, match="is not a transformation of a Cloudinary URL"):
        client.get_delivery_url(ASSET, transformation)


def test_a_delivery_url_refuses_an_asset_url_with_no_version(client):
    unversioned = {
        **ASSET,
        "secure_url": "https://res.cloudinary.com/acme/image/upload/products/mug.jpg",
    }

    with pytest.raises(ValueError, match="has no version /v1719304854/"):
        client.get_delivery_url(unversioned, "c_scale,w_300")


async def test_a_refused_call_raises_the_message_of_cloudinary(cloudinary, client, cloudinary_api):
    cloudinary_api.answers = [refused(404, f"Resource not found - {ASSET_ID}")]

    with pytest.raises(cloudinary.CloudinaryError) as raised:
        await client.get_asset(ASSET_ID)

    assert str(raised.value) == (
        f"Cloudinary answered GET {API}/resources/{ASSET_ID} with HTTP 404: Resource not found - "
        f"{ASSET_ID}"
    )


def test_a_step_of_an_app_file_takes_the_api_key_of_cloudinary(cloudinary, tmp_path):
    app_file = tmp_path / "product_photos.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
