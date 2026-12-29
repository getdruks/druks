import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qsl, urlparse

import httpx
import jwt as pyjwt
import pytest
from conftest import MANAGER_KEY, bind_ambient_session, connect_service
from cryptography.hazmat.primitives.asymmetric import rsa
from druks.db import db_session
from druks.files import File
from druks.manifests.check import check_manifests
from druks.manifests.watchers import read_answer
from druks.registry import service_registry
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import OauthExchangeError, Service
from druks.services.meta import MetaError
from druks.services.meta import client as meta_client
from druks.settings import configure_settings
from druks.testing import asgi_client, configure_app_for_test, make_settings

INSTANCE_ID = "0b6e8a52-4c1d-4f0e-9a37-5d2c8e1f7b90"
AUDIENCE = f"druks:{INSTANCE_ID}"
MANAGER = "https://manager.test"
PORTAL = f"{MANAGER}/facebook_pages"
MANAGER_TOKEN = "manager-secret"
CLIENT_ID = "1234567890123456"
APP_SECRET = "0f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c"
GRAPH = "https://graph.facebook.com/v27.0"
USER_TOKEN = "EAAuser"
PAGE = "104735068921432"
OTHER_PAGE = "109842381203385"
PERSON = "6893720454003318"
POST = "122101736312345678"
PAGE_POST = {
    "id": f"{PAGE}_{POST}",
    "permalink_url": f"https://www.facebook.com/{PAGE}/posts/{POST}",
    "created_time": "2026-12-18T09:05:02+0000",
}
COMMENT = f"{POST}_1294852117843170"
PARENT = f"{POST}_1294852117843169"
MESSAGE = "m_Wd4Nq0aRb2tPMWn9n4Q2eQ"
# Meta's app for the inbox of a Page, where a person writes a message by hand.
PAGE_INBOX_APP = 263902037430900
EVENTS = "/_external/facebook_pages/events/"
CONFIGURATION = f"""[manager]
name = "Manager"
jwks_url = "{MANAGER}/.well-known/jwks.json"
issuer = "{MANAGER}"
audience = "{AUDIENCE}"
services = ["facebook_pages"]

[urls]
endpoint = "https://instance.test"

[services.facebook_pages]
url = "{PORTAL}"
client_id = "{CLIENT_ID}"
"""
FACTS = {"url": PORTAL, "client_id": CLIENT_ID}
TOKENS = {PAGE: f"token-{PAGE}", OTHER_PAGE: f"token-{OTHER_PAGE}"}
SUBSCRIBED = httpx.Response(200, json={"success": True})
# 2026-12-18T09:05:02.431Z, in milliseconds.
SENT = 1797584702431
START = datetime(2026, 12, 1, tzinfo=UTC)


def page(page_id: str, tasks: tuple[str, ...] = ("MANAGE",)) -> dict:
    return {
        "id": page_id,
        "name": "North" if page_id == PAGE else "South",
        "access_token": f"token-{page_id}",
        "tasks": list(tasks),
    }


def pages(*listed: dict, after: str = "") -> httpx.Response:
    paging = {"cursors": {"before": "QVFIUa", "after": after or "QVFIUz"}}
    if after:
        paging["next"] = f"{GRAPH}/me/accounts?after={after}"
    return httpx.Response(200, json={"data": list(listed), "paging": paging})


def refused(status: int, **error) -> httpx.Response:
    return httpx.Response(
        status, json={"error": {"type": "OAuthException", "fbtrace_id": "Az8or2yhqkZ", **error}}
    )


def forwarded(page_id: str = PAGE, **entry) -> bytes:
    """The body in which the manager forwards one entry of an event of Meta: the entry of the
    Page, with no ``time``."""
    return json.dumps({"object": "page", "entry": [{"id": page_id, **entry}]}).encode()


def commented(
    page_id: str = PAGE,
    author: str = PERSON,
    message: str = "How much is it?",
    field: str = "feed",
    **change,
) -> bytes:
    value = {
        "from": {"id": author, "name": "Ana Lima"},
        "post_id": f"{PAGE}_{POST}",
        "comment_id": COMMENT,
        "parent_id": f"{PAGE}_{POST}",
        "created_time": 1797584702,
        "item": "comment",
        "verb": "add",
        **change,
    }
    if message:
        value["message"] = message
    return forwarded(page_id, changes=[{"field": field, "value": value}])


def messaged(sender: str, recipient: str, **message) -> bytes:
    item = {
        "sender": {"id": sender},
        "recipient": {"id": recipient},
        "timestamp": SENT,
        "message": {"mid": MESSAGE, "text": "Is it in stock?", **message},
    }
    return forwarded(messaging=[item])


def signed(body: bytes, *, key=MANAGER_KEY) -> dict[str, str]:
    issued_at = int(time.time())
    signature = pyjwt.encode(
        {
            "iss": MANAGER,
            "aud": AUDIENCE,
            "sub": f"facebook_pages:{hashlib.sha256(body).hexdigest()[:16]}",
            "body_sha256": hashlib.sha256(body).hexdigest(),
            "iat": issued_at,
            "exp": issued_at + 300,
        },
        key,
        algorithm="RS256",
        headers={"kid": "manager-1"},
    )
    return {"Content-Type": "application/json", "X-Druks-Signature": signature}


async def get_entry(client: httpx.AsyncClient) -> dict:
    entries = (await client.get("/api/services")).json()
    return next(entry for entry in entries if entry["slug"] == "facebook_pages")


@pytest.fixture
def facebook_pages(declared_services, druks_db):
    # No app of the suite uses Facebook Pages, so only these tests declare it.
    service = import_module("druks.services.facebook_pages").FacebookPages
    service_registry.register(service)
    import_module("druks.services.facebook_pages.webhooks")
    return service


@pytest.fixture
async def managed(facebook_pages, tmp_path, monkeypatch, druks_db):
    (tmp_path / "druks.toml").write_text(CONFIGURATION)
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "manager.token").write_text(MANAGER_TOKEN)
    monkeypatch.setenv("DRUKS_CONFIG", str(tmp_path / "druks.toml"))
    monkeypatch.setenv("DRUKS_SECRETS_DIR", str(secrets))
    settings = make_settings(tmp_path)
    configure_settings(settings)
    bind_ambient_session(druks_db)
    await Service.sync_configuration(druks_db)
    return settings


@pytest.fixture
async def installed(managed):
    await connect_service(
        "facebook_pages",
        identity={**FACTS, "accounts": {PAGE: "North", OTHER_PAGE: "South"}},
        secrets={},
    )
    await VaultSecret.connect(
        db_session(),
        Audience.service("facebook_pages"),
        account_id=None,
        refresh_token="",
        scopes=[],
        secrets={"access_tokens": TOKENS},
    )
    return managed


@pytest.fixture
def meta(monkeypatch):
    """The manager and Meta: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def poll(installed, facebook_pages, monkeypatch):
    client = await facebook_pages.get_client()
    clock = Mock(wraps=datetime)
    monkeypatch.setattr(meta_client, "datetime", clock)

    async def poll(position, at=0, **arguments):
        clock.now.return_value = START + timedelta(hours=at)
        position, results = await client.list_due_results(position, **arguments)
        return json.loads(json.dumps(position)), results

    return poll


@pytest.fixture
def published(monkeypatch):
    events = []

    async def publish(name, **facts):
        events.append((name, facts))

    monkeypatch.setattr("druks.signals.publish", publish)
    return events


async def test_the_first_poll_ignores_ages_that_a_post_already_reached(poll, meta):
    start, results = await poll(None)
    assert (results, meta.requests) == ([], [])
    post = {"id": f"{PAGE}_{POST}", "created_time": (START - timedelta(hours=50)).isoformat()}
    listing = [pages(post), pages()]
    meta.answers = list(listing)

    position, results = await poll(start, 1)
    assert results == []

    meta.answers = [*listing, httpx.Response(200, json={"id": post["id"]})]
    _, [result] = await poll(position, 118)
    assert result["hours"] == 168


async def test_the_page_watcher_reads_each_age_once_with_the_token_of_the_page(poll, meta):
    watcher = next(
        file
        for file in check_manifests([]).values()
        if file.emits.name == "facebook_pages.result_due"
    )
    start, _ = await poll(None)
    post = {"id": f"{OTHER_PAGE}_{POST}", "created_time": START.isoformat()}
    figures = httpx.Response(
        200,
        json={
            "insights": {"data": [{"name": "post_media_view", "values": [{"value": 82}]}]},
            "reactions": {"summary": {"total_count": 0}},
            "comments": {"summary": {"total_count": 3}},
            "shares": {"count": 2},
        },
    )
    listing = [pages(), pages(post)]
    meta.answers = [*listing, figures]
    first = read_answer(await poll(start, 48), watcher, failure=watcher.name)

    assert first["events"] == [
        {
            "live_post": f"facebook:{POST}",
            "hours": 48,
            "observed_at": "2026-12-03T00:00:00Z",
            "views": 82,
            "likes": 0,
            "comments": 3,
            "shares": 2,
        }
    ]
    assert [(request.url.path, request.headers["Authorization"]) for request in meta.requests] == [
        (f"/v27.0/{PAGE}/published_posts", f"Bearer token-{PAGE}"),
        (f"/v27.0/{OTHER_PAGE}/published_posts", f"Bearer token-{OTHER_PAGE}"),
        (f"/v27.0/{OTHER_PAGE}_{POST}", f"Bearer token-{OTHER_PAGE}"),
    ]
    assert meta.requests[-1].url.params["fields"] == (
        "insights.metric(post_media_view),reactions.type(LIKE).limit(0).summary(total_count),"
        "comments.filter(stream).limit(0).summary(total_count),shares"
    )
    meta.answers = list(listing)
    position, again = await poll(first["position"], 49)
    meta.answers = [*listing, figures]
    position, second = await poll(position, 168)
    meta.answers = list(listing)
    _, later = await poll(position, 169)

    assert [result["hours"] for result in again + second + later] == [168]


async def test_a_poll_reads_the_oldest_due_posts_first_across_pages(poll, meta):
    limit = meta_client.RESULTS_PER_POLL
    start, _ = await poll(None)
    posts = [
        {"id": f"{PAGE}_{number}", "created_time": START.isoformat()} for number in range(limit)
    ]
    oldest = {
        "id": f"{OTHER_PAGE}_{POST}",
        "created_time": (START - timedelta(hours=1)).isoformat(),
    }
    listing = [pages(*posts), pages(oldest)]
    figures = httpx.Response(200, json={"shares": {"count": 1}})
    meta.answers = [*listing, *[figures] * limit]

    position, first = await poll(start, 169)
    assert len(first) == limit
    assert len(meta.requests) == len(listing) + limit
    meta.answers = [*listing, figures]
    _, second = await poll(position, 170)

    assert first[0]["live_post"] == f"facebook:{POST}"
    assert sorted(result["live_post"] for result in first[1:] + second) == sorted(
        f"facebook:{number}" for number in range(limit)
    )


async def test_a_poll_follows_the_next_page_and_reads_only_the_requested_age(poll, meta):
    start, _ = await poll(None)
    post = {"id": f"{PAGE}_{POST}", "created_time": START.isoformat()}
    next_page = f"{GRAPH}/{PAGE}/published_posts?until={int(START.timestamp())}"
    meta.answers = [
        httpx.Response(200, json={"data": [], "paging": {"next": next_page}}),
        pages(post),
        pages(),
        httpx.Response(200, json={"comments": {"summary": {"total_count": 0}}}),
    ]

    _, [result] = await poll(start, 25, hours=[24])

    assert meta.requests[0].url.params == httpx.QueryParams(
        fields="id,created_time",
        since=int((START - timedelta(hours=24)).timestamp()) - 1,
        until=int((START + timedelta(hours=1)).timestamp()) + 1,
    )
    assert meta.requests[1].url.params["until"] == str(int(START.timestamp()))
    assert result["hours"] == 24
    assert result["comments"] == 0
    assert result["views"] is result["likes"] is result["shares"] is None


async def test_an_admin_installs_facebook_pages_for_each_page_that_the_person_manages(
    managed, meta
):
    meta.answers = [
        httpx.Response(
            200, json={"access_token": USER_TOKEN, "token_type": "bearer", "expires_in": 5183944}
        ),
        pages(
            page(PAGE, tasks=("ANALYZE", "MANAGE")),
            page("101", tasks=("ANALYZE",)),
            after="QVFIUn",
        ),
        pages(page(OTHER_PAGE)),
        SUBSCRIBED,
        SUBSCRIBED,
    ]

    async with asgi_client(configure_app_for_test(settings=managed)) as client:
        waiting = await get_entry(client)
        consent = urlparse((await client.get(waiting["installUrl"])).headers["location"])
        query = dict(parse_qsl(consent.query))
        await client.get("/api/oauth/callback", params={"state": query["state"], "code": "c-1"})
        entry = await get_entry(client)

    assert query["scope"].split(",") == [
        "pages_show_list",
        "business_management",
        "pages_manage_metadata",
        "pages_read_engagement",
        "pages_read_user_content",
        "pages_manage_engagement",
        "pages_messaging",
        "pages_manage_posts",
        "read_insights",
    ]
    _, listed, listed_next, *subscriptions = meta.requests
    assert "name" in listed.url.params["fields"].split(",")
    assert listed_next.url.params["after"] == "QVFIUn"
    assert [
        (request.method, str(request.url), request.headers["Authorization"])
        for request in subscriptions
    ] == [
        (
            "POST",
            f"{GRAPH}/{page_id}/subscribed_apps?subscribed_fields=feed%2Cmessages%2Cmessage_echoes",
            f"Bearer token-{page_id}",
        )
        for page_id in (PAGE, OTHER_PAGE)
    ]
    assert entry["facts"] == {**FACTS, "accounts": {PAGE: "North", OTHER_PAGE: "South"}}
    db_session().expunge_all()
    [grant] = await VaultSecret.list_connections(db_session(), Audience.service("facebook_pages"))
    assert grant.secrets == {"access_tokens": TOKENS, "refresh_token": ""}


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        (
            [pages(page(PAGE, tasks=("ANALYZE",)))],
            "the person manages no Facebook Page. Install Facebook Pages as a person who "
            "manages the Page",
        ),
        (
            [
                pages(page(PAGE), page(OTHER_PAGE)),
                SUBSCRIBED,
                refused(
                    403,
                    message="(#200) Requires pages_messaging permission to manage the object",
                    code=200,
                ),
            ],
            f"Meta answered POST {GRAPH}/{OTHER_PAGE}/subscribed_apps with HTTP 403: (#200) "
            "Requires pages_messaging permission to manage the object",
        ),
    ],
    ids=["no page that the person manages", "a refused subscription"],
)
async def test_an_install_that_subscribes_no_page_or_not_each_page_fails_and_keeps_nothing(
    managed, facebook_pages, meta, druks_db, answers, reason
):
    meta.answers = answers

    with pytest.raises(OauthExchangeError) as raised:
        await facebook_pages.install(druks_db, {"access_token": USER_TOKEN})

    assert raised.value.reason == reason
    assert (await facebook_pages.get()).identity == FACTS
    assert not await facebook_pages.get_grant()


@pytest.mark.parametrize(
    ("call", "answer", "path", "body", "message_id"),
    [
        (
            "send_private_reply",
            {"recipient_id": PERSON, "message_id": MESSAGE},
            f"/{OTHER_PAGE}/messages",
            {"recipient": {"comment_id": COMMENT}, "message": {"text": "Check your DMs"}},
            MESSAGE,
        ),
        (
            "reply_to_comment",
            {"id": f"{POST}_1294852117843171"},
            f"/{COMMENT}/comments",
            {"message": "Check your DMs"},
            f"{POST}_1294852117843171",
        ),
    ],
)
async def test_a_reply_goes_with_the_token_of_its_page(
    installed, facebook_pages, meta, call, answer, path, body, message_id
):
    meta.answers = [httpx.Response(200, json=answer)]
    client = await facebook_pages.get_client()

    sent = await getattr(client, call)(OTHER_PAGE, COMMENT, "Check your DMs")

    assert sent == {"message_id": message_id}
    [reply] = meta.requests
    assert (reply.method, str(reply.url), reply.headers["Authorization"]) == (
        "POST",
        f"{GRAPH}{path}",
        f"Bearer token-{OTHER_PAGE}",
    )
    assert json.loads(reply.content) == body


@pytest.mark.parametrize(
    ("account", "answers", "message"),
    [
        (
            "100000000000001",
            [],
            "Facebook Pages covers no account 100000000000001. Install Facebook Pages again as "
            "a person who manages the Page.",
        ),
        (
            PAGE,
            [refused(400, message="(#100) The comment does not exist", code=100)],
            f"Facebook Pages answered POST {GRAPH}/{COMMENT}/comments with HTTP 400: (#100) The "
            "comment does not exist",
        ),
    ],
    ids=["a page that the card does not cover", "a refusal of meta"],
)
async def test_a_reply_that_facebook_pages_cannot_send_raises_the_reason(
    installed, facebook_pages, meta, account, answers, message
):
    meta.answers = list(answers)
    client = await facebook_pages.get_client()

    with pytest.raises(MetaError) as raised:
        await client.reply_to_comment(account, COMMENT, "Thanks")

    assert str(raised.value) == message
    assert len(meta.requests) == len(answers)


@pytest.fixture
async def live_post(installed, manager_keys, published):
    body = commented()
    async with asgi_client(configure_app_for_test(settings=installed)) as api:
        await api.post(EVENTS, content=body, headers=signed(body))
    [(_, comment)] = published
    return {
        "live_post": comment["live_post"],
        "url": PAGE_POST["permalink_url"],
        "published_at": datetime(2026, 12, 18, 9, 5, 2, tzinfo=UTC),
    }


@pytest.mark.parametrize(
    ("file", "path", "answer"),
    [
        (None, "feed", {"id": PAGE_POST["id"]}),
        (
            File(id="photo", content_type="image/png"),
            "photos",
            {"id": "1357", "post_id": PAGE_POST["id"]},
        ),
    ],
    ids=["text", "photo"],
)
async def test_a_page_post_has_the_key_of_its_comments(
    facebook_pages, meta, live_post, file, path, answer
):
    client = await facebook_pages.get_client()
    meta.answers = [httpx.Response(200, json=answer), httpx.Response(200, json=PAGE_POST)]

    assert await client.publish_post(PAGE, "Our new shop", file) == live_post

    sent, read = meta.requests
    assert (sent.method, str(sent.url)) == ("POST", f"{GRAPH}/{PAGE}/{path}")
    body = json.loads(sent.content)

    if file:
        assert body["caption"] == "Our new shop"
        assert body["url"].startswith("https://instance.test/_external/files/photo?")
    else:
        assert body == {"message": "Our new shop"}
    assert (read.method, read.url.path) == ("GET", f"/v27.0/{PAGE}_{POST}")
    assert {"permalink_url", "created_time"} <= set(read.url.params["fields"].split(","))
    for request in meta.requests:
        assert request.headers["Authorization"] == f"Bearer {TOKENS[PAGE]}"


async def test_a_page_finds_the_post_that_has_its_video(
    facebook_pages, meta, live_post, monkeypatch
):
    client = await facebook_pages.get_client()
    monkeypatch.setattr("druks.services.meta.client.sleep", AsyncMock())
    video = File(id="video", content_type="video/mp4")
    cover = await File.create(
        name="cover.jpg",
        content_type="image/jpeg",
        content=b"cover bytes",
        app="shop",
        uploaded_by=None,
    )
    post = {**PAGE_POST, "attachments": {"data": [{"target": {"id": "2468"}}]}}
    other = {"id": "123", "attachments": {"data": [{"target": {"id": "5678"}}]}}
    meta.answers = [
        httpx.Response(200, json={"id": "2468"}),
        httpx.Response(200, json={"data": [other]}),
        httpx.Response(200, json={"data": [other, post]}),
        httpx.Response(200, json=PAGE_POST),
    ]

    assert await client.publish_post(PAGE, "Our new shop", video, cover) == live_post

    sent, first, second, _ = meta.requests
    assert (sent.method, str(sent.url)) == (
        "POST",
        f"https://graph-video.facebook.com/v27.0/{PAGE}/videos",
    )
    assert b'name="description"\r\n\r\nOur new shop' in sent.content
    assert b'name="file_url"\r\n\r\nhttps://instance.test/_external/files/video?' in sent.content
    assert b'name="thumb"; filename="cover.jpg"' in sent.content
    assert b"Content-Type: image/jpeg\r\n\r\ncover bytes" in sent.content
    for read in (first, second):
        assert (read.method, read.url.path) == ("GET", f"/v27.0/{PAGE}/published_posts")
        assert "attachments{target}" in read.url.params["fields"]
    for request in meta.requests:
        assert request.headers["Authorization"] == f"Bearer {TOKENS[PAGE]}"


async def test_a_page_does_not_give_a_video_id_as_a_post_key(
    installed, facebook_pages, meta, monkeypatch
):
    client = await facebook_pages.get_client()
    monkeypatch.setattr("druks.services.meta.client.sleep", AsyncMock())
    meta.answers = [httpx.Response(200, json={"id": "2468"})]
    meta.answers.extend(httpx.Response(200, json={"data": [PAGE_POST]}) for _ in range(6))

    with pytest.raises(MetaError, match="video 2468"):
        await client.publish_post(PAGE, "Our new shop", File(id="video", content_type="video/mp4"))


@pytest.mark.parametrize(
    ("file", "cover", "reason"),
    [
        (File(content_type="text/plain"), None, "text/plain"),
        (File(content_type="image/webp"), None, "image/webp"),
        (File(content_type="video/mp4"), File(content_type="video/mp4"), "video/mp4"),
        (File(content_type="image/jpeg"), File(content_type="image/jpeg"), "video"),
        (None, File(content_type="image/jpeg"), "video"),
    ],
)
async def test_a_page_refuses_invalid_media_before_it_posts(
    installed, facebook_pages, meta, file, cover, reason
):
    client = await facebook_pages.get_client()
    with pytest.raises(MetaError, match=reason):
        await client.publish_post(PAGE, "Our new shop", file, cover)
    assert not meta.requests


async def test_a_page_post_fails_with_the_reason_from_meta(installed, facebook_pages, meta):
    client = await facebook_pages.get_client()
    meta.answers = [refused(400, message="You cannot publish to this Page", code=200)]
    with pytest.raises(MetaError, match="You cannot publish to this Page"):
        await client.publish_post(PAGE, "Our new shop")


@pytest.mark.usefixtures("manager_keys")
async def test_the_events_refuse_a_body_that_the_manager_did_not_sign(installed, published):
    body = messaged(PERSON, PAGE)
    headers = signed(body, key=rsa.generate_private_key(public_exponent=65537, key_size=2048))

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        response = await client.post(EVENTS, content=body, headers=headers)

    assert response.status_code == 401
    assert published == []


async def test_a_delivery_of_meta_publishes_the_entries_of_the_pages_of_the_card(
    facebook_pages, tmp_path, published
):
    await connect_service(
        "facebook_pages",
        identity={"client_id": CLIENT_ID, "accounts": {PAGE: "North"}},
        secrets={"client_secret": APP_SECRET, "verify_token": "a-verify-token"},
    )
    await VaultSecret.connect(
        db_session(),
        Audience.service("facebook_pages"),
        account_id=None,
        refresh_token="",
        scopes=[],
        secrets={"access_tokens": {PAGE: f"token-{PAGE}"}},
    )
    item = {
        "sender": {"id": PERSON},
        "timestamp": SENT,
        "message": {"mid": MESSAGE, "text": "Is it in stock?"},
    }
    # Meta sends the entries of each Page of the Meta app in one body, each with its time.
    entries = [
        {"id": OTHER_PAGE, "time": 1797584702, "messaging": [item]},
        {"id": PAGE, "time": 1797584702, "messaging": [item]},
    ]
    body = json.dumps({"object": "page", "entry": entries}).encode()
    signature = hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()

    async with asgi_client(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = await client.post(
            EVENTS, content=body, headers={"X-Hub-Signature-256": f"sha256={signature}"}
        )

    assert response.json() == {"accepted": True}
    assert [facts["account"] for _, facts in published] == [PAGE]


@pytest.mark.usefixtures("manager_keys")
async def test_a_body_that_the_manager_forwards_twice_publishes_once(installed, published):
    body = messaged(PERSON, PAGE)

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        responses = [
            await client.post(EVENTS, content=body, headers=signed(body)) for _ in range(2)
        ]

    assert [(response.status_code, response.json()) for response in responses] == [
        (200, {"accepted": True}),
        (200, {"accepted": False, "duplicate": True}),
    ]
    assert len(published) == 1


@pytest.mark.usefixtures("manager_keys")
@pytest.mark.parametrize(
    ("body", "direction"),
    [
        (commented(), "in"),
        (commented(author=PAGE, parent_id=PARENT), "out"),
    ],
    ids=["comment", "reply of the Page"],
)
async def test_a_comment_publishes_in_the_conversation_of_the_other_person(
    installed, meta, published, body, direction
):
    if direction == "out":
        meta.answers.append(httpx.Response(200, json={"id": PARENT, "from": {"id": PERSON}}))

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        await client.post(EVENTS, content=body, headers=signed(body))

    if direction == "out":
        [read] = meta.requests
        assert (str(read.url), read.headers["Authorization"]) == (
            f"{GRAPH}/{PARENT}?fields=from",
            f"Bearer token-{PAGE}",
        )
    assert published == [
        (
            "facebook_pages.message_received",
            {
                "conversation_key": f"facebook:{PAGE}:{PERSON}",
                "message_id": COMMENT,
                "network": "facebook",
                "account": PAGE,
                "person": PERSON,
                "direction": direction,
                "author_is_bot": False,
                "kind": "comment",
                "text": "How much is it?",
                "sent_at": datetime(2026, 12, 18, 9, 5, 2, tzinfo=UTC),
                "live_post": f"facebook:{POST}",
                "comment_id": COMMENT,
            },
        )
    ]


@pytest.mark.usefixtures("manager_keys")
async def test_a_reply_of_the_page_to_itself_publishes_nothing(installed, meta, published):
    meta.answers = [httpx.Response(200, json={"id": PARENT, "from": {"id": PAGE}})]
    body = commented(author=PAGE, parent_id=PARENT)

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        response = await client.post(EVENTS, content=body, headers=signed(body))

    assert response.json() == {"accepted": True}
    assert (published, meta.answers) == ([], [])


@pytest.mark.usefixtures("manager_keys")
@pytest.mark.parametrize(
    "body",
    [
        commented(field="mention"),
        commented(item="reaction"),
        commented(verb="edited"),
        commented(author=PAGE),
        commented(message=""),
        commented(page_id="100000000000001"),
    ],
    ids=[
        "another field",
        "another item",
        "another verb",
        "of the page",
        "with no text",
        "on a page that the card does not cover",
    ],
)
async def test_a_change_that_is_no_new_comment_of_a_person_publishes_nothing(
    installed, published, body
):
    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        response = await client.post(EVENTS, content=body, headers=signed(body))

    assert response.json() == {"accepted": True}
    assert published == []


@pytest.mark.usefixtures("manager_keys")
@pytest.mark.parametrize(
    ("body", "direction"),
    [
        (messaged(PERSON, PAGE), "in"),
        (messaged(PAGE, PERSON, is_echo=True), "out"),
    ],
    ids=["from the person", "from the page"],
)
async def test_a_message_publishes_with_the_other_person_and_its_direction(
    installed, published, body, direction
):
    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        await client.post(EVENTS, content=body, headers=signed(body))

    assert published == [
        (
            "facebook_pages.message_received",
            {
                "conversation_key": f"facebook:{PAGE}:{PERSON}",
                "message_id": MESSAGE,
                "network": "facebook",
                "account": PAGE,
                "person": PERSON,
                "direction": direction,
                "author_is_bot": False,
                "kind": "dm",
                "text": "Is it in stock?",
                "sent_at": datetime(2026, 12, 18, 9, 5, 2, 431000, tzinfo=UTC),
                "live_post": "",
                "comment_id": "",
            },
        )
    ]


@pytest.mark.usefixtures("manager_keys")
@pytest.mark.parametrize(
    ("app_id", "author_is_bot"),
    [(int(CLIENT_ID), True), (PAGE_INBOX_APP, False)],
    ids=["from the Meta app of the card", "from the inbox of the Page"],
)
async def test_the_echo_of_a_message_has_a_bot_as_its_author_when_the_app_of_the_card_sent_it(
    installed, published, app_id, author_is_bot
):
    body = messaged(PAGE, PERSON, is_echo=True, app_id=app_id)

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        await client.post(EVENTS, content=body, headers=signed(body))

    [(_, event)] = published
    assert event["author_is_bot"] is author_is_bot


@pytest.mark.usefixtures("manager_keys")
async def test_a_public_reply_from_druks_has_a_bot_as_its_author(
    installed, facebook_pages, meta, published
):
    sender = await facebook_pages.get_client()
    meta.answers = [
        httpx.Response(200, json={"id": COMMENT}),
        httpx.Response(200, json={"id": PARENT, "from": {"id": PERSON}}),
    ]
    await sender.reply_to_comment(PAGE, PARENT, "In our shop.")
    body = commented(author=PAGE, parent_id=PARENT, message="In our shop.")

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        await client.post(EVENTS, content=body, headers=signed(body))

    [(_, event)] = published
    assert event["author_is_bot"] is True
