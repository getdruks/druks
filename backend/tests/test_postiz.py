import json
import logging
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from druks.durable.exceptions import FatalError
from druks.files import File
from druks.manifests.check import check_manifests
from druks.manifests.steps import find_method
from druks.registry import service_registry
from druks.services import ServiceConnectError
from druks.services.constants import RESULTS_PER_POLL
from pydantic import ValidationError

API_URL = "https://postiz.example.com/api"
API = f"{API_URL}/public/v1"
KEY = "1f0c9a4e7b2d8c3f5a6e9b0d4c7a2f1e8b3d6c9a"
LINKEDIN = {
    "id": "cm4ean69r0003w8w1cdomox9n",
    "name": "Acme",
    "identifier": "linkedin",
    "disabled": False,
}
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
# The time of the first poll of the watcher.
START = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)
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
PUBLISH_APP = """
apiVersion: druks/v1
kind: App
name: social
workflows:
  - name: publish
    runs: {onDemand: true}
    inputs:
      - {name: channel, type: text}
      - {name: text, type: text}
      - {name: asset, type: file}
      - {name: publish_at, type: time}
    steps:
      - name: check
        call: postiz.get_channel
        with:
          channel_id: "{{ workflow.channel }}"
        outputs:
          - {name: name, type: text}
          - {name: network, type: text}
          - {name: is_disabled, type: boolean}
          - {name: needs_media, type: boolean}
      - name: upload
        call: postiz.upload_file
        with:
          file: "{{ workflow.asset }}"
        outputs:
          - {name: media_id, type: text}
          - {name: media_path, type: text}
      - name: draft
        call: postiz.create_draft
        with:
          channel_id: "{{ workflow.channel }}"
          text: "{{ workflow.text }}"
          media_id: "{{ workflow.media_id }}"
          media_path: "{{ workflow.media_path }}"
          publish_at: "{{ workflow.publish_at }}"
        outputs:
          - {name: post_id, type: text}
      - name: send
        call: postiz.schedule_post
        with:
          post_id: "{{ workflow.post_id }}"
      - name: confirm
        call: postiz.get_post
        with:
          post_id: "{{ workflow.post_id }}"
        outputs:
          - {name: state, type: text}
          - {name: live_post, type: text, optional: true}
          - {name: url, type: text, optional: true}
          - {name: published_at, type: time, optional: true}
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
async def client(postiz, card):
    return await postiz.Postiz.get_client()


@pytest.fixture
def settings(postiz):
    return postiz.Postiz.settings_model(api_url=API_URL, api_key=KEY)


@pytest.fixture
def poll(postiz, card, monkeypatch):
    """One poll of the watcher, ``at`` hours after the first poll. Druks keeps the position
    as JSON between two polls."""
    clock = Mock(wraps=datetime)
    monkeypatch.setattr("druks.services.client.datetime", clock)

    async def poll(position, at=0, **arguments):
        clock.now.return_value = START + timedelta(hours=at)
        client = await postiz.Postiz.get_client()
        position, results = await client.list_due_results(position, **arguments)
        return json.loads(json.dumps(position)), results

    return poll


def post(post_id: str, hours: float, **fields) -> dict:
    """A published post as Postiz lists it, published ``hours`` after the first poll, with
    ``fields`` over its own."""
    return {
        "id": post_id,
        "publishDate": (START + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "state": "PUBLISHED",
        "releaseId": f"urn:li:share:{post_id}",
        "integration": {"id": LINKEDIN["id"], "providerIdentifier": "linkedin"},
        **fields,
    }


def listed(*posts: dict) -> httpx.Response:
    return httpx.Response(200, json={"posts": list(posts)})


def figures(*series: dict) -> httpx.Response:
    return httpx.Response(200, json=list(series))


def series(label: str, *totals: tuple) -> dict:
    """The figure ``label`` of a post, with each ``(date, total)`` of ``totals``."""
    return {
        "label": label,
        "data": [{"total": total, "date": date} for date, total in totals],
        "percentageChange": 0,
    }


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


async def test_connecting_an_http_address_says_why_the_card_refuses_it(postiz, druks_client):
    response = await druks_client.post(
        "/api/services/postiz", json={"api_url": "http://postiz.example.com/api", "api_key": KEY}
    )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "API URL: The API URL must be an https:// address, such as https://api.postiz.com."
    )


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
    created = [
        {"postId": "cm4post", "integration": LINKEDIN["id"]},
        {"postId": "cm4post2", "integration": "x-1"},
    ]
    analytics = [series("Likes", ("2027-01-05", "150"), ("2027-01-06", "175"))]
    postiz_api.answers = [
        httpx.Response(200, json=[LINKEDIN]),
        httpx.Response(200, json=connect),
        httpx.Response(201, json=MEDIA),
        httpx.Response(201, json=created),
        httpx.Response(200, json={"posts": [{"id": "cm4post", "group": "g1"}]}),
        httpx.Response(200, json={}),
        httpx.Response(200, json=analytics),
    ]
    client = await postiz.Postiz.get_client()

    assert await client.list_integrations() == [LINKEDIN]
    assert (
        await client.create_connect_link("linkedin", "https://acme.example/done") == connect["url"]
    )
    assert await client.upload("launch.png", b"\x89PNG") == MEDIA
    assert await client.create_post(POST) == {
        "posts": [
            {"post_id": "cm4post", "integration": LINKEDIN["id"]},
            {"post_id": "cm4post2", "integration": "x-1"},
        ]
    }
    assert await client.list_posts("2027-01-04T00:00:00Z", "2027-01-11T00:00:00Z") == [
        {"id": "cm4post", "group": "g1"}
    ]
    await client.delete_post("cm4post")
    assert await client.get_post_analytics("cm4post") == analytics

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
        ("GET", httpx.URL(f"{API}/analytics/post/cm4post", params={"date": "7"})),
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


def test_an_app_can_publish_with_only_postiz_calls(postiz, tmp_path):
    app_file = tmp_path / "social.yaml"
    app_file.write_text(PUBLISH_APP)

    check_manifests([app_file])


async def test_an_upload_gives_the_id_and_path_for_a_post(client, postiz_api):
    postiz_api.answers = [httpx.Response(201, json=MEDIA)]
    file = File(name="launch", content_type="image/png", content=b"\x89PNG")

    assert await client.upload_file(file) == {
        "media_id": MEDIA["id"],
        "media_path": MEDIA["path"],
    }

    [request] = postiz_api.requests
    assert (request.method, str(request.url), request.headers["Authorization"]) == (
        "POST",
        f"{API}/upload",
        KEY,
    )
    assert b'name="file"; filename="launch"' in request.content
    assert b"Content-Type: image/png\r\n\r\n\x89PNG" in request.content


@pytest.mark.parametrize(
    ("network", "needs_media"),
    [
        ("instagram", True),
        ("instagram-standalone", True),
        ("tiktok", True),
        ("youtube", True),
        ("linkedin-page", False),
    ],
)
async def test_a_channel_gives_its_name_network_and_media_rule(
    client, postiz_api, network, needs_media
):
    channel = {"id": "0042", "name": "Acme España", "identifier": network, "disabled": True}
    postiz_api.answers = [httpx.Response(200, json=[LINKEDIN, channel])]

    assert await client.get_channel("0042") == {
        "name": "Acme España",
        "network": network,
        "is_disabled": True,
        "needs_media": needs_media,
    }


async def test_an_unknown_channel_fails_the_call(postiz, client, postiz_api):
    postiz_api.answers = [httpx.Response(200, json=[LINKEDIN])]

    with pytest.raises(postiz.PostizError, match="unknown"):
        await client.get_channel("unknown")


async def test_a_youtube_draft_uses_the_upload_cover_and_first_line(client, postiz_api):
    channel = {"id": "video", "name": "Acme", "identifier": "youtube", "disabled": False}
    postiz_api.answers = [
        httpx.Response(200, json=[channel]),
        httpx.Response(201, json=[{"postId": "draft", "integration": "video"}]),
    ]
    text = "Launch\nSee the video."

    assert await client.create_draft(
        channel_id="video",
        text=text,
        media_id="clip",
        media_path="/clip.mp4",
        cover_path=MEDIA["path"],
        publish_at=POST["date"],
    ) == {"post_id": "draft"}

    _, request = postiz_api.requests
    assert (request.method, str(request.url)) == ("POST", f"{API}/posts")
    media = {"id": "clip", "path": "/clip.mp4", "thumbnail": MEDIA["path"]}
    assert json.loads(request.content) == {
        "type": "draft",
        "date": POST["date"],
        "shortLink": False,
        "tags": [],
        "posts": [
            {
                "integration": {"id": "video"},
                "value": [{"content": text, "image": [media]}],
                "settings": {"__type": "youtube", "type": "public", "title": "Launch"},
            }
        ],
    }


@pytest.mark.parametrize(
    ("network", "settings"),
    [
        ("instagram", {"post_type": "post"}),
        ("instagram-standalone", {"post_type": "post"}),
        ("x", {"who_can_reply_post": "everyone"}),
        ("youtube", {"type": "public", "title": "A" * 100}),
        (
            "tiktok",
            {
                "content_posting_method": "DIRECT_POST",
                "privacy_level": "PUBLIC_TO_EVERYONE",
                "comment": True,
                "duet": True,
                "stitch": True,
                "autoAddMusic": "no",
                "brand_content_toggle": False,
                "brand_organic_toggle": False,
            },
        ),
    ],
)
async def test_a_draft_uses_the_settings_of_its_network(client, postiz_api, network, settings):
    channel = {"id": "video", "name": "Acme", "identifier": network, "disabled": False}
    postiz_api.answers = [
        httpx.Response(200, json=[channel]),
        httpx.Response(201, json=[{"postId": "draft", "integration": "video"}]),
    ]

    await client.create_draft(
        channel_id="video", text="Launch", media_id="clip", media_path="/clip.mp4", title="A" * 101
    )

    assert json.loads(postiz_api.requests[-1].content)["posts"][0]["settings"] == {
        "__type": network,
        **settings,
    }


async def test_a_network_that_needs_a_file_refuses_text_alone(postiz, client, postiz_api):
    channel = {"id": "photos", "name": "Acme", "identifier": "instagram", "disabled": False}
    postiz_api.answers = [httpx.Response(200, json=[channel])]

    with pytest.raises(postiz.PostizError, match="instagram"):
        await client.create_draft(channel_id="photos", text="Launch")


async def test_scheduling_changes_only_the_draft_with_the_given_id(client, postiz_api):
    postiz_api.answers = [
        listed(post("other", 0), post("draft/1", 1, state="DRAFT")),
        httpx.Response(200, json={"id": "draft/1", "state": "QUEUE"}),
    ]

    assert await client.schedule_post("draft/1") == {"state": "QUEUE"}

    read, change = postiz_api.requests
    assert (read.method, read.url.path) == ("GET", "/api/public/v1/posts")
    assert (change.method, str(change.url)) == ("PUT", f"{API}/posts/draft%2F1/status")
    assert json.loads(change.content) == {"status": "schedule"}


@pytest.mark.parametrize("state", ["QUEUE", "PUBLISHED"])
async def test_scheduling_again_keeps_a_post_that_left_draft(client, postiz_api, state):
    postiz_api.answers = [listed(post("sent", 0, state=state))]

    assert await client.schedule_post("sent") == {"state": state}


@pytest.mark.parametrize("state", ["ERROR", "DRAFT"])
async def test_a_failed_post_never_counts_as_sent(postiz, client, postiz_api, state):
    reason = "The account is closed."
    error = reason if state == "ERROR" else None
    postiz_api.answers = [listed(post("refused", 0, state=state, error=error))]

    if state == "DRAFT":
        postiz_api.answers.append(httpx.Response(200, json={"state": "ERROR", "error": reason}))

    with pytest.raises(postiz.PostizError, match="The account is closed"):
        await client.schedule_post("refused")


async def test_a_post_outside_the_list_fails_the_call(postiz, client, postiz_api):
    postiz_api.answers = [listed(post("other", 0))]

    with pytest.raises(postiz.PostizError, match="absent"):
        await client.get_post("absent")


async def test_a_live_post_gives_its_key_url_and_time(client, postiz_api):
    live = post(
        "sent",
        0,
        integration={"providerIdentifier": "facebook"},
        releaseId="394_572",
        releaseURL="https://facebook.com/394/posts/572",
    )
    postiz_api.answers = [listed(post("other", 0), live)]

    assert await client.get_post("sent") == {
        "state": "PUBLISHED",
        "error": None,
        "live_post": "facebook:572",
        "url": live["releaseURL"],
        "published_at": live["publishDate"],
    }


@pytest.mark.parametrize(
    ("state", "release_id"),
    [("QUEUE", None), ("PUBLISHED", "missing"), ("PUBLISHED", "pending_review")],
)
async def test_a_post_without_a_live_id_gives_its_state_without_a_key(
    client, postiz_api, state, release_id
):
    channel = {"providerIdentifier": "tiktok"}
    postiz_api.answers = [
        listed(post("clip", 0, state=state, integration=channel, releaseId=release_id))
    ]

    result = await client.get_post("clip")

    assert (result["state"], result["live_post"], result["url"]) == (state, None, None)


async def test_a_poll_skips_a_post_that_tiktok_still_checks(poll, postiz_api):
    start, _ = await poll(None)
    channel = {"providerIdentifier": "tiktok"}
    postiz_api.answers = [
        listed(
            post("pending", 1, integration=channel, releaseId="pending_review"),
            post("live", 2, integration=channel, releaseId="7247303576418566913"),
        ),
        figures(),
    ]

    _, results = await poll(start, 60)

    assert [result["live_post"] for result in results] == ["tiktok:7247303576418566913"]


async def test_the_first_poll_starts_at_now_and_a_post_gives_no_age_that_it_reached_before(
    poll, postiz_api
):
    start, results = await poll(None)
    assert (results, postiz_api.requests) == ([], [])
    # The post was 50 hours old at the first poll.
    old = post("cm4old", -50)
    postiz_api.answers = [listed(old)]
    position, results = await poll(start, 1)
    assert results == []

    postiz_api.answers = [listed(old), figures()]
    _, results = await poll(position, 118)

    assert [result["hours"] for result in results] == [168]


async def test_a_poll_reads_the_figures_only_of_a_published_post_that_reached_an_age(
    poll, postiz_api
):
    start, _ = await poll(None)
    postiz_api.answers = [
        listed(
            post("cm4due", 1),
            post("cm4young", 10),
            post("cm4queued", 1, state="QUEUE"),
            post("cm4failed", 1, state="ERROR"),
            post("cm4unknown", 1, releaseId=""),
            post("cm4missing", 1, releaseId="missing"),
            post("cm4weekly", 1, intervalInDays=7),
        ),
        figures(),
    ]

    _, results = await poll(start, 30, hours=[24])

    assert [result["live_post"] for result in results] == ["linkedin:urn:li:share:cm4due"]
    assert [request.url.path for request in postiz_api.requests] == [
        "/api/public/v1/posts",
        "/api/public/v1/analytics/post/cm4due",
    ]


async def test_a_post_gives_one_result_for_each_age(poll, postiz_api):
    start, _ = await poll(None)
    live = post("cm4post", 1)
    postiz_api.answers = [listed(live), figures()]
    position, first = await poll(start, 49)
    postiz_api.answers = [listed(live)]
    position, again = await poll(position, 50)
    postiz_api.answers = [listed(live), figures()]
    position, second = await poll(position, 169)
    postiz_api.answers = [listed(live)]
    _, last = await poll(position, 170)

    assert [result["hours"] for result in first + again + second + last] == [48, 168]
    assert postiz_api.answers == []


async def test_a_post_that_reached_both_ages_during_a_break_gives_only_the_newest(poll, postiz_api):
    start, _ = await poll(None)
    live = post("cm4post", 1)
    postiz_api.answers = [listed(live), figures()]
    position, results = await poll(start, 200)
    postiz_api.answers = [listed(live)]
    _, later = await poll(position, 201)

    assert [result["hours"] for result in results + later] == [168]


async def test_a_backlog_over_the_limit_comes_oldest_first_over_two_polls(postiz, poll, postiz_api):
    limit = RESULTS_PER_POLL
    start, _ = await poll(None)
    # One post each hour, which Postiz lists newest first.
    posts = [post(f"cm4post{number:02}", number + 1) for number in range(limit + 2)]
    postiz_api.answers = [listed(*reversed(posts)), *[figures()] * limit]
    position, first = await poll(start, 60)
    assert len(postiz_api.requests) == 1 + limit

    postiz_api.answers = [listed(*reversed(posts)), figures(), figures()]
    _, second = await poll(position, 61)

    assert len(first) == limit
    assert [result["live_post"] for result in first + second] == [
        f"linkedin:urn:li:share:{each['id']}" for each in posts
    ]
    # The second search reaches back to the first post that waited, which became due at 59.
    assert [
        request.url for request in postiz_api.requests if request.url.path.endswith("/posts")
    ] == [
        httpx.URL(
            f"{API}/posts",
            params={
                "startDate": (START - timedelta(hours=168)).isoformat(),
                "endDate": (START + timedelta(hours=12)).isoformat(),
            },
        ),
        httpx.URL(
            f"{API}/posts",
            params={
                "startDate": (START + timedelta(hours=59 - 168)).isoformat(),
                "endDate": (START + timedelta(hours=13)).isoformat(),
            },
        ),
    ]


async def test_a_result_names_the_post_on_its_network_and_the_time_of_the_read(poll, postiz_api):
    start, _ = await poll(None)
    page = {"id": "cm4page", "providerIdentifier": "linkedin-page"}
    facebook = {"id": "cm4facebook", "providerIdentifier": "facebook"}
    x = {"id": "cm4x", "providerIdentifier": "x"}
    postiz_api.answers = [
        listed(
            post("cm4post1", 1, integration=page),
            post("cm4post2", 2, integration=facebook, releaseId="104857600_122100000002"),
            post("cm4post3", 3, integration=x, releaseId="1879000000000000001"),
        ),
        figures(),
        figures(),
        figures(),
    ]

    _, results = await poll(start, 60)

    read_at = START + timedelta(hours=60)
    assert [(result["live_post"], result["observed_at"]) for result in results] == [
        ("linkedin:urn:li:share:cm4post1", read_at),
        ("facebook:122100000002", read_at),
        ("x:1879000000000000001", read_at),
    ]


async def test_each_figure_is_the_newest_total_of_its_labels_and_null_when_postiz_has_none(
    poll, postiz_api
):
    start, _ = await poll(None)
    postiz_api.answers = [
        listed(post("cm4post1", 1), post("cm4post2", 2), post("cm4post3", 3)),
        figures(
            # The newest day has no number yet.
            series("Views", ("2027-01-06", "80"), ("2027-01-08", None), ("2027-01-07", "120")),
            series("Likes", ("2027-01-07", "0")),
            series("Comments", ("2027-01-07", "4")),
        ),
        figures(
            series("Impressions", ("2027-01-07", "900")),
            series("Reactions", ("2027-01-07", "12")),
            series("Replies", ("2027-01-07", "3")),
            series("Retweets", ("2027-01-07", "5")),
        ),
        # Postiz answers an empty list when the network failed.
        figures(),
    ]

    _, results = await poll(start, 60)

    assert [
        {figure: result[figure] for figure in ("views", "likes", "comments", "shares")}
        for result in results
    ] == [
        {"views": 120, "likes": 0, "comments": 4, "shares": None},
        {"views": 900, "likes": 12, "comments": 3, "shares": 5},
        {"views": None, "likes": None, "comments": None, "shares": None},
    ]


@pytest.mark.parametrize("method", ["request", "send", "remember_sent", "gone"])
def test_a_step_takes_only_a_call_that_the_client_names(declared_services, method):
    service_registry.register(import_module("druks.services.postiz").Postiz)

    assert "channel_id" in find_method("postiz.get_channel", "The step")[1].parameters
    with pytest.raises(FatalError, match=f"the client of 'postiz' has no call '{method}'"):
        find_method(f"postiz.{method}", "The step")
