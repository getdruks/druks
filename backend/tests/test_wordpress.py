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

DOMAIN = "blog.example.com"
API = f"https://{DOMAIN}/wp-json"
POSTS = f"{API}/wp/v2/posts"
USERNAME = "ana"
PASSWORD = "abcd EFGH 1234 ijkl MNOP 6789"
AUTHORIZATION = "Basic YW5hOmFiY2QgRUZHSCAxMjM0IGlqa2wgTU5PUCA2Nzg5"
CARD = SimpleNamespace(
    identity={"domain": DOMAIN, "username": USERNAME}, secrets={"api_key": PASSWORD}
)
DRAFT = {
    "id": 42,
    "status": "draft",
    "slug": "spring-menu",
    "title": {"raw": "Spring menu", "rendered": "Spring menu"},
    "content": {
        "raw": "<!-- wp:paragraph --><p>Asparagus is back.</p><!-- /wp:paragraph -->",
        "rendered": "\n<p>Asparagus is back.</p>\n",
    },
    "categories": [3],
    "tags": [7],
    "featured_media": 9,
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: blog_drafts
workflows:
  - name: list_drafts
    runs: {onDemand: true}
    steps:
      - name: list_drafts
        run: |
          curl -s -u "ana:$WORDPRESS_API_KEY" \\
            "https://blog.example.com/wp-json/wp/v2/posts?status=draft&context=edit"
        secrets: [wordpress.api_key]
"""


def refused(status: int, code: str, message: str) -> httpx.Response:
    """WordPress's error JSON."""
    return httpx.Response(
        status, json={"code": code, "message": message, "data": {"status": status}}
    )


@pytest.fixture
def wordpress(declared_services):
    # No app of the suite uses WordPress, so only the tests that need it declare it.
    module = import_module("druks.services.wordpress")
    service_registry.register(module.Wordpress)
    return module


@pytest.fixture
def settings(wordpress):
    return wordpress.Wordpress.settings_model(domain=DOMAIN, username=USERNAME, api_key=PASSWORD)


@pytest.fixture
def wordpress_api(monkeypatch):
    """WordPress: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(wordpress, monkeypatch):
    monkeypatch.setattr(wordpress.Wordpress, "get", AsyncMock(return_value=CARD))
    return await wordpress.Wordpress.get_client()


async def test_the_card_names_the_user_of_the_application_password(
    wordpress, settings, wordpress_api
):
    user = {"id": 2, "name": "Ana Lima", "username": USERNAME, "roles": ["author"]}
    wordpress_api.answers = [httpx.Response(200, json=user)]

    assert await wordpress.Wordpress.verify(settings) == {
        "display_name": "Ana Lima",
        "roles": "author",
    }

    [request] = wordpress_api.requests
    assert (request.method, request.url) == (
        "GET",
        httpx.URL(f"{API}/wp/v2/users/me", params={"context": "edit"}),
    )
    assert request.headers["Authorization"] == AUTHORIZATION


async def test_the_card_refuses_a_password_that_wordpress_does_not_accept(
    wordpress, settings, wordpress_api
):
    message = "The provided password is an invalid application password."
    wordpress_api.answers = [refused(401, "incorrect_password", message)]

    with pytest.raises(ServiceConnectError) as raised:
        await wordpress.Wordpress.verify(settings)

    assert str(raised.value) == (
        f"WordPress answered GET {API}/wp/v2/users/me with HTTP 401: incorrect_password: {message}"
    )


@pytest.mark.parametrize(
    "domain",
    ["https://blog.example.com", "blog.example.com/news", "blog.example.com:8443"],
    ids=["scheme", "path", "port"],
)
def test_the_card_takes_only_the_domain_of_the_site(wordpress, domain):
    with pytest.raises(ValidationError, match="The domain must be a host name"):
        wordpress.Wordpress.settings_model(domain=domain, username=USERNAME, api_key=PASSWORD)


def test_the_authorization_is_basic_auth_of_the_username_and_the_password(wordpress):
    assert wordpress.Wordpress.Authentication.get_authorization(CARD) == AUTHORIZATION


async def test_each_call_sends_wordpress_the_post_with_the_application_password(
    client, wordpress_api
):
    image = b"\xff\xd8\xff\xe0\x00\x10JFIF"
    fields = {"title": "Spring menu", "content": "<p>Asparagus is back.</p>", "categories": [3]}
    wordpress_api.answers = [
        httpx.Response(201, json={"id": 9}),
        httpx.Response(201, json=DRAFT),
        httpx.Response(200, json=DRAFT),
        httpx.Response(200, json=DRAFT),
        httpx.Response(200, json=DRAFT),
        httpx.Response(200, json={**DRAFT, "status": "publish"}),
    ]

    await client.upload_media("cover.jpg", image)
    await client.create_draft(fields)
    assert await client.get_post(42, {"context": "edit"}) == DRAFT
    await client.update_draft(42, {"featured_media": 9})
    await client.publish_post(42)

    assert [(request.method, request.url) for request in wordpress_api.requests] == [
        ("POST", httpx.URL(f"{API}/wp/v2/media")),
        ("POST", httpx.URL(POSTS)),
        ("GET", httpx.URL(f"{POSTS}/42", params={"context": "edit"})),
        ("GET", httpx.URL(f"{POSTS}/42", params={"context": "edit"})),
        ("POST", httpx.URL(f"{POSTS}/42")),
        ("POST", httpx.URL(f"{POSTS}/42")),
    ]
    assert {request.headers["Authorization"] for request in wordpress_api.requests} == {
        AUTHORIZATION
    }
    upload, create, _, _, update, publish = wordpress_api.requests
    assert upload.headers["Content-Type"].startswith("multipart/form-data; boundary=")
    assert b'name="file"; filename="cover.jpg"' in upload.content
    assert image in upload.content
    assert [json.loads(request.content) for request in (create, update, publish)] == [
        {**fields, "status": "draft"},
        {"featured_media": 9},
        {"status": "publish"},
    ]


async def test_update_draft_never_takes_a_published_post_offline(wordpress, client, wordpress_api):
    wordpress_api.answers = [httpx.Response(200, json={**DRAFT, "status": "publish"})]

    with pytest.raises(ValueError, match="publish_post publishes"):
        await client.update_draft(42, {"status": "draft"})
    with pytest.raises(wordpress.WordpressError, match="The post 42 is publish, not a draft."):
        await client.update_draft(42, {"featured_media": 9})

    [read] = wordpress_api.requests
    assert read.method == "GET"


async def test_list_posts_reads_each_page_of_the_posts(client, wordpress_api):
    wordpress_api.answers = [
        httpx.Response(200, json=[{"id": 3}, {"id": 2}], headers={"X-WP-TotalPages": "2"}),
        httpx.Response(200, json=[{"id": 1}], headers={"X-WP-TotalPages": "2"}),
    ]

    assert await client.list_posts({"status": "draft"}) == [{"id": 3}, {"id": 2}, {"id": 1}]

    assert [request.url for request in wordpress_api.requests] == [
        httpx.URL(POSTS, params={"status": "draft", "per_page": 100, "page": 1}),
        httpx.URL(POSTS, params={"status": "draft", "per_page": 100, "page": 2}),
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(
                403,
                "rest_cannot_create",
                "Sorry, you are not allowed to create posts as this user.",
            ),
            "HTTP 403: rest_cannot_create: Sorry, you are not allowed to create posts as this "
            "user.",
        ),
        (httpx.Response(404, text="<html>Page not found</html>"), "HTTP 404: Not Found"),
    ],
    ids=["missing capability", "answer with no json"],
)
async def test_a_refused_call_raises_the_message_of_wordpress(
    wordpress, client, wordpress_api, answer, reason
):
    wordpress_api.answers = [answer]

    with pytest.raises(wordpress.WordpressError) as raised:
        await client.create_draft({"title": "Spring menu"})

    assert str(raised.value) == f"WordPress answered POST {POSTS} with {reason}"


def test_a_step_of_an_app_file_takes_the_application_password_of_wordpress(wordpress, tmp_path):
    app_file = tmp_path / "blog_drafts.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
