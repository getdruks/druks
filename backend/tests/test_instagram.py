import hashlib
import hmac
import json
import time
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call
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
from druks.settings import configure_settings
from druks.testing import asgi_client, configure_app_for_test, make_settings

INSTANCE_ID = "0b6e8a52-4c1d-4f0e-9a37-5d2c8e1f7b90"
AUDIENCE = f"druks:{INSTANCE_ID}"
MANAGER = "https://manager.test"
PORTAL = f"{MANAGER}/instagram"
MANAGER_TOKEN = "manager-secret"
CLIENT_ID = "1234567890123456"
APP_SECRET = "0f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c"
GRAPH = "https://graph.facebook.com/v27.0"
USER_TOKEN = "EAAuser"
ACCOUNT = "17841405822304914"
PAGE = "104735068921432"
OTHER_ACCOUNT = "17841400008460056"
OTHER_PAGE = "109842381203385"
PERSON = "6893720454003318"
MEDIA = "17918195224117851"
COMMENT = "17865799348089039"
PARENT = "17865799348089038"
EVENTS = "/_external/instagram/events/"
CONFIGURATION = f"""[manager]
name = "Manager"
jwks_url = "{MANAGER}/.well-known/jwks.json"
issuer = "{MANAGER}"
audience = "{AUDIENCE}"
services = ["instagram"]

[urls]
endpoint = "https://instance.test"

[services.instagram]
url = "{PORTAL}"
client_id = "{CLIENT_ID}"
"""
FACTS = {"url": PORTAL, "client_id": CLIENT_ID}
COVERAGE = {"accounts": {ACCOUNT: "north", OTHER_ACCOUNT: "south"}}
# The access token of the Page of each account.
TOKENS = {ACCOUNT: f"token-{PAGE}", OTHER_ACCOUNT: f"token-{OTHER_PAGE}"}
SUBSCRIBED = httpx.Response(200, json={"success": True})
# 2026-12-18T09:05:02.431Z, in milliseconds.
SENT = 1797584702431
START = datetime(2026, 12, 1, tzinfo=UTC)


def page(page_id: str, account: str = "", tasks: tuple[str, ...] = ("MANAGE",)) -> dict:
    """A Page of Meta's ``/me/accounts``, with its token, the tasks of the person on it, and
    the Instagram account ``account`` that is linked to it."""
    listed = {"id": page_id, "access_token": f"token-{page_id}", "tasks": list(tasks)}
    if account:
        listed["instagram_business_account"] = {
            "id": account,
            "username": "north" if account == ACCOUNT else "south",
        }
    return listed


def pages(*listed: dict, after: str = "") -> httpx.Response:
    """One answer page of ``/me/accounts``. ``after`` names the next answer page."""
    paging = {"cursors": {"before": "QVFIUa", "after": after or "QVFIUz"}}
    if after:
        paging["next"] = f"{GRAPH}/me/accounts?after={after}"
    return httpx.Response(200, json={"data": list(listed), "paging": paging})


def refused(status: int, **error) -> httpx.Response:
    """Meta's error JSON."""
    return httpx.Response(
        status, json={"error": {"type": "OAuthException", "fbtrace_id": "Az8or2yhqkZ", **error}}
    )


def forwarded(**entry) -> bytes:
    """The body in which the manager forwards one entry of an event of Meta: the entry of the
    account, with no ``time``."""
    return json.dumps({"object": "instagram", "entry": [{"id": ACCOUNT, **entry}]}).encode()


def commented(author: str = PERSON, text: str = "How much is it?", **fields) -> bytes:
    """A comment of ``author``. Meta leaves out the text of a comment with no text."""
    value = {
        "from": {"id": author, "username": "ana.lima"},
        "media": {"id": MEDIA, "media_product_type": "FEED"},
        "id": COMMENT,
        **fields,
    }
    if text:
        value["text"] = text
    return forwarded(changes=[{"field": "comments", "value": value}])


def messaged(sender: str, recipient: str, **message) -> bytes:
    item = {
        "sender": {"id": sender},
        "recipient": {"id": recipient},
        "timestamp": SENT,
        "message": {"mid": "aWdfZAG1faXRlbToxOklH", "text": "Is it in stock?", **message},
    }
    return forwarded(messaging=[item])


def signed(body: bytes, *, delivery: str = "", key=MANAGER_KEY) -> dict[str, str]:
    """The headers of the manager for ``body``, signed for the delivery ``delivery``, or else
    for the delivery that the body names."""
    issued_at = int(time.time())
    signature = pyjwt.encode(
        {
            "iss": MANAGER,
            "aud": AUDIENCE,
            "sub": f"instagram:{delivery or hashlib.sha256(body).hexdigest()[:16]}",
            "body_sha256": hashlib.sha256(body).hexdigest(),
            "iat": issued_at,
            "exp": issued_at + 300,
        },
        key,
        algorithm="RS256",
        headers={"kid": "manager-1"},
    )
    return {"Content-Type": "application/json", "X-Druks-Signature": signature}


async def grant_tokens(access_tokens: dict[str, str]) -> None:
    """The grant that an install leaves: the access token of the Page of each account."""
    await VaultSecret.connect(
        db_session(),
        Audience.service("instagram"),
        account_id=None,
        refresh_token="",
        scopes=[],
        secrets={"access_tokens": access_tokens},
    )


async def get_entry(client: httpx.AsyncClient) -> dict:
    entries = (await client.get("/api/services")).json()
    return next(entry for entry in entries if entry["slug"] == "instagram")


@pytest.fixture
def instagram(declared_services, druks_db):
    # No app of the suite uses Instagram, so only these tests declare it.
    service = import_module("druks.services.instagram").Instagram
    service_registry.register(service)
    import_module("druks.services.instagram.webhooks")
    return service


@pytest.fixture
async def managed(instagram, tmp_path, monkeypatch, druks_db):
    """An installation whose manager manages Instagram, with the card of its configuration."""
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
    await connect_service("instagram", identity={**FACTS, **COVERAGE}, secrets={})
    await grant_tokens(TOKENS)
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
async def poll(installed, instagram, monkeypatch):
    client = await instagram.get_client()
    clock = Mock(wraps=datetime)
    monkeypatch.setattr("druks.services.client.datetime", clock)

    async def poll(position, at=0):
        clock.now.return_value = START + timedelta(hours=at)
        position, results = await client.list_due_results(position)
        return json.loads(json.dumps(position)), results

    return poll


@pytest.fixture
def published(monkeypatch):
    events = []

    async def publish(_session, name, **facts):
        events.append((name, facts))

    monkeypatch.setattr("druks.signals.publish", publish)
    return events


async def test_the_instagram_watcher_reads_each_age_with_the_token_of_the_linked_page(poll, meta):
    watcher = next(
        file for file in check_manifests([]).values() if file.emits.name == "instagram.result_due"
    )
    start, _ = await poll(None)
    post = {"id": MEDIA, "timestamp": START.isoformat()}
    figures = pages(
        {"name": "views", "values": [{"value": 93}]},
        {"name": "likes", "values": [{"value": 8}]},
        {"name": "comments", "values": [{"value": 0}]},
        {"name": "shares", "values": [{"value": 2}]},
    )
    meta.answers = [pages(), pages(post), figures]
    first = read_answer(await poll(start, 48), watcher, failure=watcher.name)

    assert first["events"] == [
        {
            "live_post": f"instagram:{MEDIA}",
            "hours": 48,
            "observed_at": "2026-12-03T00:00:00Z",
            "views": 93,
            "likes": 8,
            "comments": 0,
            "shares": 2,
        }
    ]
    *listings, insights = meta.requests
    assert {(request.url.path, request.headers["Authorization"]) for request in listings} == {
        (f"/v27.0/{ACCOUNT}/media", f"Bearer token-{PAGE}"),
        (f"/v27.0/{OTHER_ACCOUNT}/media", f"Bearer token-{OTHER_PAGE}"),
    }
    assert insights.headers["Authorization"] == listings[-1].headers["Authorization"]
    assert insights.url.path == f"/v27.0/{MEDIA}/insights"
    assert insights.url.params["metric"] == "views,likes,comments,shares"
    meta.answers = [pages(), pages(post), figures]
    _, [second] = await poll(first["position"], 168)
    assert second["hours"] == 168


async def test_a_post_that_reached_both_ages_gives_only_the_newest_result(poll, meta):
    start, _ = await poll(None)
    post = {"id": MEDIA, "timestamp": START.isoformat()}
    meta.answers = [pages(post), pages(), pages({"name": "views", "values": [{"value": 7}]})]

    position, [result] = await poll(start, 200)
    meta.answers = [pages(post), pages()]
    _, later = await poll(position, 201)

    assert result["hours"] == 168
    assert result["views"] == 7
    assert result["likes"] is result["comments"] is result["shares"] is None
    assert later == []


async def test_a_refusal_for_one_post_leaves_its_figures_empty_and_the_poll_continues(poll, meta):
    start, _ = await poll(None)
    meta.answers = [
        pages({"id": MEDIA, "timestamp": START.isoformat()}, after="QVFIUn"),
        pages({"id": "17918195224117852", "timestamp": (START + timedelta(hours=1)).isoformat()}),
        pages(),
        refused(400, code=100, message="The media does not support insights."),
        pages({"name": "likes", "values": [{"value": 4}]}),
    ]

    _, [first, second] = await poll(start, 50)

    assert meta.requests[1].url.params["after"] == "QVFIUn"
    assert first["live_post"] == f"instagram:{MEDIA}"
    assert first["views"] is first["likes"] is first["comments"] is first["shares"] is None
    assert second["likes"] == 4


@pytest.mark.parametrize("code", [190, 10, 4])
async def test_a_token_permission_or_rate_error_stops_the_poll(poll, meta, code):
    start, _ = await poll(None)
    meta.answers = [
        pages({"id": MEDIA, "timestamp": START.isoformat()}),
        pages(),
        refused(400, code=code, message="Meta refused the request."),
    ]

    with pytest.raises(MetaError, match="Meta refused the request"):
        await poll(start, 48)


async def test_an_admin_installs_instagram_through_the_manager_for_the_installation(managed, meta):
    meta.answers = [
        httpx.Response(
            200, json={"access_token": USER_TOKEN, "token_type": "bearer", "expires_in": 5183944}
        ),
        pages(page(PAGE, ACCOUNT)),
        SUBSCRIBED,
    ]

    async with asgi_client(configure_app_for_test(settings=managed)) as client:
        waiting = await get_entry(client)
        consent = urlparse((await client.get(waiting["installUrl"])).headers["location"])
        query = dict(parse_qsl(consent.query))
        callback = await client.get(
            "/api/oauth/callback", params={"state": query["state"], "code": "c-1"}
        )
        entry = await get_entry(client)

    assert (waiting["connected"], waiting["installUrl"]) == (False, "/api/oauth/instagram/install")
    assert (consent.netloc, consent.path) == ("www.facebook.com", "/v27.0/dialog/oauth")
    assert callback.status_code == 200
    exchange, listed, _ = meta.requests
    assert "instagram_business_account{id,username}" in listed.url.params["fields"]
    assert (str(exchange.url), exchange.headers["Authorization"]) == (
        f"{PORTAL}/oauth/token",
        f"Bearer {MANAGER_TOKEN}",
    )
    assert entry["connected"]
    assert entry["facts"] == {**FACTS, "accounts": {ACCOUNT: "north"}}
    db_session().expunge_all()
    [grant] = await VaultSecret.list_connections(db_session(), Audience.service("instagram"))
    # The grant keeps the token of the Page, and no token of the person.
    assert (grant.account_id, grant.secrets) == (
        None,
        {"access_tokens": {ACCOUNT: f"token-{PAGE}"}, "refresh_token": ""},
    )


async def test_the_install_subscribes_each_page_that_the_person_manages_with_an_account(
    managed, instagram, meta, druks_db
):
    meta.answers = [
        pages(
            page(PAGE, ACCOUNT, tasks=("ANALYZE", "MANAGE")),
            # A Page whose insights alone the person reads.
            page("101", "17841400000000101", tasks=("ANALYZE",)),
            after="QVFIUn",
        ),
        pages(page("102"), page(OTHER_PAGE, OTHER_ACCOUNT)),
        SUBSCRIBED,
        SUBSCRIBED,
    ]

    await instagram.install(druks_db, {"access_token": USER_TOKEN})

    _, listed_next, *subscriptions = meta.requests
    assert listed_next.url.params["after"] == "QVFIUn"
    assert [
        (request.method, str(request.url), request.headers["Authorization"])
        for request in subscriptions
    ] == [
        ("POST", f"{GRAPH}/{PAGE}/subscribed_apps?subscribed_fields=feed", f"Bearer token-{PAGE}"),
        (
            "POST",
            f"{GRAPH}/{OTHER_PAGE}/subscribed_apps?subscribed_fields=feed",
            f"Bearer token-{OTHER_PAGE}",
        ),
    ]
    assert (await instagram.get()).identity == {**FACTS, **COVERAGE}
    assert (await instagram.get_client()).access_tokens == TOKENS


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        (
            [pages(page(PAGE, ACCOUNT, tasks=("ANALYZE",)), page(OTHER_PAGE))],
            "the person manages no Facebook Page with a linked Instagram account. Link the "
            "Instagram account to a Page, and install Instagram as a person who manages the Page",
        ),
        (
            [
                pages(page(PAGE, ACCOUNT)),
                refused(
                    403,
                    message="(#200) Requires pages_manage_metadata permission to manage the object",
                    code=200,
                ),
            ],
            f"Meta answered POST {GRAPH}/{PAGE}/subscribed_apps with HTTP 403: (#200) Requires "
            "pages_manage_metadata permission to manage the object",
        ),
    ],
    ids=["no page with an account", "refused subscription"],
)
async def test_an_install_that_subscribes_no_page_fails_and_keeps_nothing(
    managed, instagram, meta, druks_db, answers, reason
):
    meta.answers = answers

    with pytest.raises(OauthExchangeError) as raised:
        await instagram.install(druks_db, {"access_token": USER_TOKEN})

    assert raised.value.reason == reason
    assert (await instagram.get()).identity == FACTS
    assert not await instagram.get_grant()


async def test_a_new_install_replaces_the_accounts_of_the_card(
    installed, instagram, meta, druks_db
):
    meta.answers = [pages(page(OTHER_PAGE, OTHER_ACCOUNT)), SUBSCRIBED]

    card = await instagram.get()
    card.updated_at = previous_install = datetime(2026, 1, 1, tzinfo=UTC)

    await instagram.install(druks_db, {"access_token": "EAAnew"})

    assert card.updated_at > previous_install
    assert (await instagram.get()).identity == {**FACTS, "accounts": {OTHER_ACCOUNT: "south"}}
    assert (await instagram.get_client()).access_tokens == {OTHER_ACCOUNT: f"token-{OTHER_PAGE}"}


@pytest.mark.parametrize(
    ("call", "answer", "path", "body", "message_id"),
    [
        (
            "send_private_reply",
            {"recipient_id": PERSON, "message_id": "aWdfZAG1faXRlbToxOklH"},
            f"/{OTHER_ACCOUNT}/messages",
            {"recipient": {"comment_id": COMMENT}, "message": {"text": "Check your DMs"}},
            "aWdfZAG1faXRlbToxOklH",
        ),
        (
            "reply_to_comment",
            {"id": "17873440459141029"},
            f"/{COMMENT}/replies",
            {"message": "Check your DMs"},
            "17873440459141029",
        ),
    ],
)
async def test_a_reply_goes_with_the_token_of_the_page_of_its_account(
    installed, instagram, meta, call, answer, path, body, message_id
):
    meta.answers = [httpx.Response(200, json=answer)]
    client = await instagram.get_client()

    sent = await getattr(client, call)(OTHER_ACCOUNT, COMMENT, "Check your DMs")

    assert sent == {"message_id": message_id}
    [reply] = meta.requests
    assert (reply.method, str(reply.url), reply.headers["Authorization"]) == (
        "POST",
        f"{GRAPH}{path}",
        f"Bearer token-{OTHER_PAGE}",
    )
    assert json.loads(reply.content) == body


async def test_a_reply_from_an_account_that_instagram_does_not_cover_sends_nothing(
    installed, instagram, meta
):
    client = await instagram.get_client()

    with pytest.raises(MetaError) as raised:
        await client.reply_to_comment("17841499999999999", COMMENT, "Thanks")

    assert str(raised.value) == (
        "Instagram covers no account 17841499999999999. Link the account to a Facebook Page "
        "that you manage, and install Instagram again."
    )
    assert meta.requests == []


@pytest.mark.usefixtures("manager_keys")
@pytest.mark.parametrize(
    ("file", "cover"),
    [
        (File(id="shop", content_type="image/jpeg"), None),
        (
            File(id="shop", content_type="video/quicktime"),
            File(id="cover", content_type="image/jpeg"),
        ),
    ],
    ids=["picture", "reel"],
)
async def test_instagram_publishes_ready_media_with_the_key_of_its_comments(
    installed, instagram, meta, published, file, cover, monkeypatch
):
    client = await instagram.get_client()
    pause = AsyncMock()
    monkeypatch.setattr("druks.services.meta.client.sleep", pause)
    meta.answers = [
        httpx.Response(200, json={"id": "123"}),
        httpx.Response(200, json={"status_code": "IN_PROGRESS"}),
        httpx.Response(200, json={"status_code": "FINISHED"}),
        httpx.Response(200, json={"id": MEDIA}),
        httpx.Response(
            200,
            json={
                "id": MEDIA,
                "permalink": "https://www.instagram.com/p/shop/",
                "timestamp": "2026-12-18T09:05:02+0000",
            },
        ),
    ]

    result = await client.publish_post(ACCOUNT, "Our new shop", file, cover)

    create, first, second, publish, read = meta.requests
    assert (create.method, str(create.url)) == ("POST", f"{GRAPH}/{ACCOUNT}/media")
    body = json.loads(create.content)
    assert body["caption"] == "Our new shop"
    if cover:
        assert body["media_type"] == "REELS"
        assert body["share_to_feed"]
        assert body["video_url"].startswith("https://instance.test/_external/files/shop?")
        assert body["cover_url"].startswith("https://instance.test/_external/files/cover?")
    else:
        assert body["image_url"].startswith("https://instance.test/_external/files/shop?")
    for check in (first, second):
        assert (check.method, check.url.path) == ("GET", "/v27.0/123")
        assert check.url.params["fields"] == "status_code,status"
    pause.assert_awaited_once_with(60)
    assert (publish.method, str(publish.url)) == ("POST", f"{GRAPH}/{ACCOUNT}/media_publish")
    assert json.loads(publish.content) == {"creation_id": "123"}
    assert (read.method, read.url.path) == ("GET", f"/v27.0/{MEDIA}")
    assert read.url.params["fields"] == "permalink,timestamp"
    for request in meta.requests:
        assert request.headers["Authorization"] == f"Bearer {TOKENS[ACCOUNT]}"

    meta.answers = [httpx.Response(200, json={"timestamp": "2026-12-18T09:15:00+0000"})]
    comment = commented()
    async with asgi_client(configure_app_for_test(settings=installed)) as api:
        await api.post(EVENTS, content=comment, headers=signed(comment))
    [(_, facts)] = published
    assert result == {
        "live_post": facts["live_post"],
        "url": "https://www.instagram.com/p/shop/",
        "published_at": datetime(2026, 12, 18, 9, 5, 2, tzinfo=UTC),
    }


@pytest.mark.parametrize(
    ("file", "cover", "reason"),
    [
        (File(content_type="image/png"), None, "image/png"),
        (File(content_type="video/webm"), None, "video/webm"),
        (File(content_type="video/mp4"), File(content_type="image/png"), "image/png"),
    ],
)
async def test_instagram_refuses_invalid_media_before_it_creates_a_container(
    installed, instagram, meta, file, cover, reason
):
    client = await instagram.get_client()
    with pytest.raises(MetaError, match=reason):
        await client.publish_post(ACCOUNT, "Our new shop", file, cover)
    assert not meta.requests


async def test_a_post_that_is_live_without_its_address_fails_with_the_id_of_the_post(
    installed, instagram, meta
):
    client = await instagram.get_client()
    meta.answers = [
        httpx.Response(200, json={"id": "123"}),
        httpx.Response(200, json={"status_code": "FINISHED"}),
        httpx.Response(200, json={"id": MEDIA}),
        refused(500, code=2, message="An unexpected error has occurred."),
    ]

    with pytest.raises(MetaError, match=f"published the post {MEDIA}"):
        await client.publish_post(
            ACCOUNT, "Our new shop", File(id="shop", content_type="image/jpeg")
        )


@pytest.mark.parametrize("status", ["ERROR", "EXPIRED", "IN_PROGRESS"])
async def test_instagram_reports_the_status_of_a_container_that_it_cannot_publish(
    installed, instagram, meta, monkeypatch, status
):
    client = await instagram.get_client()
    pause = AsyncMock()
    monkeypatch.setattr("druks.services.meta.client.sleep", pause)
    checks = 6 if status == "IN_PROGRESS" else 1
    meta.answers = [httpx.Response(200, json={"id": "123"})]
    meta.answers.extend(httpx.Response(200, json={"status_code": status}) for _ in range(checks))

    with pytest.raises(MetaError, match=status):
        await client.publish_post(
            ACCOUNT, "Our new shop", File(id="shop", content_type="video/mp4")
        )

    assert pause.await_args_list == [call(60)] * (checks - 1)
    assert not meta.answers


@pytest.mark.usefixtures("manager_keys")
@pytest.mark.parametrize(
    "headers",
    [
        lambda body: signed(
            body, key=rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ),
        lambda body: signed(body, delivery="0123456789abcdef"),
    ],
    ids=["another key", "another delivery"],
)
async def test_the_events_refuse_a_body_that_the_manager_did_not_sign_for_it(
    installed, published, headers
):
    body = messaged(PERSON, ACCOUNT)

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        response = await client.post(EVENTS, content=body, headers=headers(body))

    assert response.status_code == 401
    assert published == []


async def test_a_delivery_of_meta_publishes_the_entries_of_the_accounts_of_the_card(
    instagram, tmp_path, published
):
    await connect_service(
        "instagram",
        identity={"client_id": CLIENT_ID, "accounts": {ACCOUNT: "north"}},
        secrets={"client_secret": APP_SECRET, "verify_token": "a-verify-token"},
    )
    await grant_tokens({ACCOUNT: f"token-{PAGE}"})
    item = {
        "sender": {"id": PERSON},
        "timestamp": SENT,
        "message": {"mid": "aWdfZAG1faXRlbToxOklH", "text": "Is it in stock?"},
    }
    # Meta sends the entries of each account of the Meta app in one body, each with its time.
    entries = [
        {"id": OTHER_ACCOUNT, "time": 1797584702, "messaging": [item]},
        {"id": ACCOUNT, "time": 1797584702, "messaging": [item]},
    ]
    body = json.dumps({"object": "instagram", "entry": entries}).encode()
    signature = hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()

    async with asgi_client(configure_app_for_test(settings=make_settings(tmp_path))) as client:
        response = await client.post(
            EVENTS, content=body, headers={"X-Hub-Signature-256": f"sha256={signature}"}
        )

    assert response.json() == {"accepted": True}
    assert [facts["account"] for _, facts in published] == [ACCOUNT]


@pytest.mark.usefixtures("manager_keys")
async def test_a_body_that_the_manager_forwards_twice_publishes_once(installed, published):
    body = messaged(PERSON, ACCOUNT)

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
        (commented(author=ACCOUNT, parent_id=PARENT), "out"),
    ],
    ids=["comment", "reply of the account"],
)
async def test_a_comment_publishes_in_the_conversation_of_the_other_person(
    installed, meta, published, body, direction
):
    if direction == "out":
        meta.answers.append(httpx.Response(200, json={"id": PARENT, "from": {"id": PERSON}}))
    meta.answers.append(
        httpx.Response(200, json={"timestamp": "2026-12-18T09:05:02+0000", "id": COMMENT})
    )

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        await client.post(EVENTS, content=body, headers=signed(body))

    assert published == [
        (
            "instagram.message_received",
            {
                "conversation_key": f"instagram:{ACCOUNT}:{PERSON}",
                "message_id": COMMENT,
                "network": "instagram",
                "account": ACCOUNT,
                "person": PERSON,
                "direction": direction,
                "author_is_bot": False,
                "kind": "comment",
                "text": "How much is it?",
                "sent_at": datetime(2026, 12, 18, 9, 5, 2, tzinfo=UTC),
                "live_post": f"instagram:{MEDIA}",
                "comment_id": COMMENT,
            },
        )
    ]
    if direction == "out":
        parent, read = meta.requests
        assert str(parent.url) == f"{GRAPH}/{PARENT}?fields=from"
    else:
        [read] = meta.requests
    assert (str(read.url), read.headers["Authorization"]) == (
        f"{GRAPH}/{COMMENT}?fields=timestamp",
        f"Bearer token-{PAGE}",
    )


@pytest.mark.usefixtures("manager_keys")
async def test_a_public_reply_from_druks_has_a_bot_as_its_author(
    installed, instagram, meta, published
):
    sender = await instagram.get_client()
    meta.answers = [
        httpx.Response(200, json={"id": COMMENT}),
        httpx.Response(200, json={"id": PARENT, "from": {"id": PERSON}}),
        httpx.Response(200, json={"timestamp": "2026-12-18T09:05:02+0000", "id": COMMENT}),
    ]
    await sender.reply_to_comment(ACCOUNT, PARENT, "In our shop.")
    body = commented(author=ACCOUNT, parent_id=PARENT, text="In our shop.")

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        await client.post(EVENTS, content=body, headers=signed(body))

    [(_, event)] = published
    assert event["author_is_bot"] is True


@pytest.mark.usefixtures("manager_keys")
@pytest.mark.parametrize(
    ("body", "answers"),
    [
        (commented(author=ACCOUNT), []),
        (commented(text=""), []),
        (
            commented(author=ACCOUNT, parent_id=PARENT),
            [httpx.Response(200, json={"id": PARENT, "from": {"id": ACCOUNT}})],
        ),
    ],
    ids=["no reply", "no text", "reply to the account itself"],
)
async def test_a_comment_without_another_person_or_text_publishes_nothing(
    installed, meta, published, body, answers
):
    meta.answers = list(answers)

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        response = await client.post(EVENTS, content=body, headers=signed(body))

    assert response.json() == {"accepted": True}
    assert (published, meta.answers) == ([], [])


@pytest.mark.usefixtures("manager_keys")
@pytest.mark.parametrize(
    ("body", "direction"),
    [
        (messaged(PERSON, ACCOUNT), "in"),
        # Meta sends each message that the account sends back to it, as an echo.
        (messaged(ACCOUNT, PERSON, is_echo=True), "out"),
    ],
    ids=["from the person", "from the account"],
)
async def test_a_message_publishes_with_the_other_person_and_its_direction(
    installed, published, body, direction
):
    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        await client.post(EVENTS, content=body, headers=signed(body))

    assert published == [
        (
            "instagram.message_received",
            {
                "conversation_key": f"instagram:{ACCOUNT}:{PERSON}",
                "message_id": "aWdfZAG1faXRlbToxOklH",
                "network": "instagram",
                "account": ACCOUNT,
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
async def test_the_echo_of_a_private_reply_from_druks_has_a_bot_as_its_author(
    installed, instagram, meta, published
):
    sender = await instagram.get_client()
    message_id = "aWdfZAG1faXRlbToxOklH"
    meta.answers = [httpx.Response(200, json={"recipient_id": PERSON, "message_id": message_id})]
    await sender.send_private_reply(ACCOUNT, COMMENT, "In our shop.")
    body = messaged(ACCOUNT, PERSON, is_echo=True, mid=message_id, text="In our shop.")

    async with asgi_client(configure_app_for_test(settings=installed)) as client:
        await client.post(EVENTS, content=body, headers=signed(body))

    [(_, event)] = published
    assert event["author_is_bot"] is True
