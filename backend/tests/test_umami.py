import json
import uuid
from datetime import UTC, datetime
from itertools import pairwise
from types import SimpleNamespace
from unittest import mock

import httpx
import pytest
from druks.services import ResourceError
from druks.services.exceptions import ServiceConnectError
from druks.services.umami import Umami, UmamiError
from pydantic import ValidationError

ADA_CAFE = {"id": "4f2c0a3e-8b1d-4e6f-9a7c-2d5b8e1f3a60", "domain": "ada.cafe"}
GRACE_BAR = {"id": "9d1e7b52-3c4a-4f8e-b6d0-5a2c8e7f1b93", "domain": "grace.bar"}


def _settings(**extra):
    values = {"url": "https://umami.example/", "api_key": "key"}
    values.update(extra)
    return Umami.Settings(**values)


def _umami(monkeypatch, answer):
    """Umami behind httpx, connected, answering each request with ``answer``.
    Returns the requests it received."""
    requests: list[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return answer(request)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle))
    )
    monkeypatch.setattr(
        Umami,
        "get",
        mock.AsyncMock(
            return_value=SimpleNamespace(
                identity={"url": "https://umami.example"}, secrets={"api_key": "key"}
            )
        ),
    )
    return requests


@pytest.fixture
def clock(monkeypatch):
    """The time that the client reads, in an installation in New York."""
    monkeypatch.setattr(
        "druks.services.umami.client.get_settings",
        lambda: SimpleNamespace(timezone="America/New_York"),
    )
    clock = SimpleNamespace(now=None)
    umami_datetime = mock.Mock(wraps=datetime)
    umami_datetime.now.side_effect = lambda zone: clock.now.astimezone(zone)
    monkeypatch.setattr("druks.services.umami.client.datetime", umami_datetime)
    return clock


def _umami_websites(monkeypatch, websites, answer):
    """Umami with ``websites``, answering each request for the tags of a website with
    ``answer``. Returns the requests it received."""

    def handle(request):
        if request.url.path == "/api/websites":
            return httpx.Response(200, json={"data": websites, "count": len(websites)})
        return answer(request)

    return _umami(monkeypatch, handle)


async def _list_daily_visits(position, **arguments):
    umami = await Umami.get_client()
    return await umami.list_daily_visits(position, **arguments)


def _days(visits):
    return [visit["day"] for visit in visits]


def test_umami_settings_want_a_public_https_url():
    assert _settings(url=" https://umami.example/ ").url == "https://umami.example"
    with pytest.raises(ValidationError, match="https"):
        _settings(url="http://umami.example")


async def test_umami_accepts_a_key_that_can_list_websites(monkeypatch):
    requests = _umami(monkeypatch, lambda request: httpx.Response(200, json={"data": []}))

    assert await Umami.verify(_settings()) == {}

    [listed] = requests
    assert str(listed.url) == "https://umami.example/api/websites?pageSize=1"
    assert listed.headers["Authorization"] == "Bearer key"


async def test_umami_rejects_a_key_the_instance_refuses(monkeypatch):
    _umami(monkeypatch, lambda request: httpx.Response(401))

    with pytest.raises(ServiceConnectError, match="API key"):
        await Umami.verify(_settings())


async def test_umami_rejects_a_refusal_with_an_error_body_of_another_server(monkeypatch):
    _umami(monkeypatch, lambda request: httpx.Response(404, json={"error": "Not Found"}))

    with pytest.raises(ServiceConnectError, match="API key"):
        await Umami.verify(_settings())


async def test_umami_rejects_a_url_it_cannot_reach(monkeypatch):
    def down(request):
        raise httpx.ConnectError("down")

    _umami(monkeypatch, down)

    with pytest.raises(ServiceConnectError, match="could not reach"):
        await Umami.verify(_settings())


def test_a_website_id_follows_its_resource_name(druks_without_remote_config):
    website = Umami.Websites("ada-cafe")

    assert uuid.UUID(website.website_id).version == 5
    assert Umami.Websites("ada-cafe").website_id == website.website_id
    assert Umami.Websites("ada-bakery").website_id != website.website_id


# A user's key gets 401 for a website that does not exist; an admin's key gets null.
@pytest.mark.parametrize("missing", [(401, b""), (200, b"null")])
async def test_creating_a_missing_website_sends_its_id_and_domain(
    monkeypatch, druks_without_remote_config, missing
):
    status_code, content = missing
    requests = _umami(
        monkeypatch,
        lambda request: (
            httpx.Response(status_code, content=content)
            if request.method == "GET"
            else httpx.Response(200, json={})
        ),
    )
    website = Umami.Websites("ada-cafe")

    await website.create(domain="ada-cafe.acme.workers.dev")

    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", f"/api/websites/{website.website_id}"),
        ("POST", "/api/websites"),
    ]
    assert json.loads(requests[-1].content) == {
        "id": website.website_id,
        "name": website.name,
        "domain": "ada-cafe.acme.workers.dev",
    }


async def test_creating_a_website_that_exists_does_not_post(
    monkeypatch, druks_without_remote_config
):
    requests = _umami(monkeypatch, lambda request: httpx.Response(200, json={"id": "abc"}))

    await Umami.Websites("ada-cafe").create(domain="ada-cafe.acme.workers.dev")

    assert [request.method for request in requests] == ["GET"]


async def test_updating_a_website_sets_its_domain(monkeypatch, druks_without_remote_config):
    requests = _umami(monkeypatch, lambda request: httpx.Response(200, json={}))
    website = Umami.Websites("ada-cafe")

    await website.update(domain="www.ada.cafe")

    [updated] = requests
    assert (updated.method, updated.url.path) == ("POST", f"/api/websites/{website.website_id}")
    assert json.loads(updated.content) == {"domain": "www.ada.cafe"}


@pytest.mark.parametrize("status_code", [401, 404])
async def test_deleting_a_missing_website_is_done(
    monkeypatch, druks_without_remote_config, status_code
):
    _umami(monkeypatch, lambda request: httpx.Response(status_code))

    await Umami.Websites("ada-cafe").delete()


async def test_a_refused_website_names_the_step(monkeypatch, druks_without_remote_config):
    # Umami answers 400 to a domain without a dot.
    _umami(
        monkeypatch,
        lambda request: httpx.Response(401 if request.method == "GET" else 400),
    )

    with pytest.raises(ResourceError, match=r"create on websites/ada-cafe failed: .*\(400\)"):
        await Umami.Websites("ada-cafe").create(domain="ada-cafe")


async def test_the_websites_come_from_each_page_of_the_list(monkeypatch):
    pages = {"1": [ADA_CAFE], "2": [GRACE_BAR]}
    _umami(
        monkeypatch,
        lambda request: httpx.Response(
            200, json={"data": pages[request.url.params["page"]], "count": 2}
        ),
    )
    umami = await Umami.get_client()

    assert await umami.list_websites() == [ADA_CAFE, GRACE_BAR]


async def test_the_first_poll_starts_today_and_reads_it_once_it_ends(monkeypatch, clock):
    requests = _umami_websites(
        monkeypatch,
        [ADA_CAFE],
        lambda request: httpx.Response(200, json=[{"utm": "hero", "views": 4}]),
    )
    # 10:00 on 2027-01-04 in New York.
    clock.now = datetime(2027, 1, 4, 15, tzinfo=UTC)

    position, visits = await _list_daily_visits(None)

    assert (visits, requests) == ([], [])
    # 23:30 in New York, and the next day in UTC.
    clock.now = datetime(2027, 1, 5, 4, 30, tzinfo=UTC)
    assert await _list_daily_visits(position) == (position, [])
    assert requests == []
    clock.now = datetime(2027, 1, 5, 5, 10, tzinfo=UTC)
    position, visits = await _list_daily_visits(position)
    assert position == {"last_day": "2027-01-04", "last_website": ""}
    assert _days(visits) == ["2027-01-04"]
    assert [request.url.path for request in requests] == [
        "/api/websites",
        f"/api/websites/{ADA_CAFE['id']}/utm/metrics",
    ]


async def test_each_ended_day_is_one_request_from_local_midnight_to_local_midnight(
    monkeypatch, clock
):
    answers = iter([[], [{"utm": "hero", "views": 2}], [{"utm": "hero", "views": 3}]])
    requests = _umami_websites(
        monkeypatch, [ADA_CAFE], lambda request: httpx.Response(200, json=next(answers))
    )
    # New York moves its clocks forward on 2027-03-14, so that day has 23 hours.
    clock.now = datetime(2027, 3, 16, 13, tzinfo=UTC)

    position, visits = await _list_daily_visits({"last_day": "2027-03-12", "last_website": ""})

    assert position == {"last_day": "2027-03-15", "last_website": ""}
    assert _days(visits) == ["2027-03-14", "2027-03-15"]
    tag_requests = requests[1:]
    assert {request.url.params["type"] for request in tag_requests} == {"utm_content"}
    midnights = [
        datetime(2027, 3, 13, 5, tzinfo=UTC),
        datetime(2027, 3, 14, 5, tzinfo=UTC),
        datetime(2027, 3, 15, 4, tzinfo=UTC),
        datetime(2027, 3, 16, 4, tzinfo=UTC),
    ]
    assert [
        (int(request.url.params["startAt"]), int(request.url.params["endAt"]))
        for request in tag_requests
    ] == [
        (int(start.timestamp() * 1000), int(end.timestamp() * 1000) - 1)
        for start, end in pairwise(midnights)
    ]


async def test_each_tag_of_each_website_of_a_day_is_one_visit(monkeypatch, clock):
    tags = {
        ADA_CAFE["id"]: iter(
            [
                [{"utm": "hero", "views": 12}, {"utm": "footer", "views": 3}],
                [{"utm": "hero", "views": 5}],
            ]
        ),
        GRACE_BAR["id"]: iter([[{"utm": "hero", "views": 7}], []]),
    }
    _umami_websites(
        monkeypatch,
        [GRACE_BAR, ADA_CAFE],
        lambda request: httpx.Response(200, json=next(tags[request.url.path.split("/")[3]])),
    )
    clock.now = datetime(2027, 1, 6, 15, tzinfo=UTC)

    _, visits = await _list_daily_visits({"last_day": "2027-01-03", "last_website": ""})

    ada_cafe = {"website_id": ADA_CAFE["id"], "domain": "ada.cafe", "observed_at": clock.now}
    grace_bar = {"website_id": GRACE_BAR["id"], "domain": "grace.bar", "observed_at": clock.now}
    assert visits == [
        {**ada_cafe, "utm_content": "hero", "day": "2027-01-04", "pageviews": 12},
        {**ada_cafe, "utm_content": "footer", "day": "2027-01-04", "pageviews": 3},
        {**grace_bar, "utm_content": "hero", "day": "2027-01-04", "pageviews": 7},
        {**ada_cafe, "utm_content": "hero", "day": "2027-01-05", "pageviews": 5},
    ]


async def test_a_website_in_the_arguments_is_the_only_one_read(monkeypatch, clock):
    requests = _umami_websites(
        monkeypatch, [ADA_CAFE, GRACE_BAR], lambda request: httpx.Response(200, json=[])
    )
    clock.now = datetime(2027, 1, 5, 15, tzinfo=UTC)

    await _list_daily_visits(
        {"last_day": "2027-01-03", "last_website": ""}, website=GRACE_BAR["id"]
    )

    assert [request.url.path for request in requests] == [
        "/api/websites",
        f"/api/websites/{GRACE_BAR['id']}/utm/metrics",
    ]


async def test_a_failed_day_comes_with_the_next_poll(monkeypatch, clock):
    answers = iter(
        [
            httpx.Response(200, json=[{"utm": "hero", "views": 1}]),
            httpx.Response(500),
            httpx.Response(200, json=[{"utm": "hero", "views": 1}]),
            httpx.Response(200, json=[{"utm": "hero", "views": 2}]),
        ]
    )
    _umami_websites(monkeypatch, [ADA_CAFE], lambda request: next(answers))
    clock.now = datetime(2027, 1, 6, 15, tzinfo=UTC)
    saved = {"last_day": "2027-01-03", "last_website": ""}

    with pytest.raises(UmamiError, match="HTTP 500") as failed:
        await _list_daily_visits(saved)
    position, visits = await _list_daily_visits(saved)

    assert failed.value.status_code == 500
    assert position == {"last_day": "2027-01-05", "last_website": ""}
    assert [(visit["day"], visit["pageviews"]) for visit in visits] == [
        ("2027-01-04", 1),
        ("2027-01-05", 2),
    ]


async def test_a_poll_at_its_limit_leaves_the_next_website_to_the_next_poll(monkeypatch, clock):
    _umami_websites(
        monkeypatch,
        [ADA_CAFE, GRACE_BAR],
        lambda request: httpx.Response(200, json=[{"utm": "hero", "views": 1}]),
    )
    monkeypatch.setattr("druks.services.umami.client.REQUESTS_PER_POLL", 3)
    clock.now = datetime(2027, 1, 6, 15, tzinfo=UTC)

    position, visits = await _list_daily_visits({"last_day": "2027-01-03", "last_website": ""})

    assert position == {"last_day": "2027-01-04", "last_website": ADA_CAFE["id"]}
    assert [(visit["day"], visit["domain"]) for visit in visits] == [
        ("2027-01-04", "ada.cafe"),
        ("2027-01-04", "grace.bar"),
        ("2027-01-05", "ada.cafe"),
    ]
    position, visits = await _list_daily_visits(position)
    assert position == {"last_day": "2027-01-05", "last_website": ""}
    assert [(visit["day"], visit["domain"]) for visit in visits] == [("2027-01-05", "grace.bar")]
