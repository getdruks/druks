import json
import logging
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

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


@pytest.fixture
def poll(postiz, card, monkeypatch):
    """One poll of the watcher, ``at`` hours after the first poll. Druks keeps the position
    as JSON between two polls."""
    clock = Mock(wraps=datetime)
    monkeypatch.setattr(postiz.client, "datetime", clock)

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
    limit = postiz.client.RESULTS_PER_POLL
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
