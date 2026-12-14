import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError

API = "https://api.dataforseo.com"
LOGIN = "ana@acme.test"
KEY = "secret-dataforseo-password"
# Basic and the base64 of LOGIN:KEY.
AUTHORIZATION = "Basic YW5hQGFjbWUudGVzdDpzZWNyZXQtZGF0YWZvcnNlby1wYXNzd29yZA=="
CARD = SimpleNamespace(identity={"login": LOGIN}, secrets={"api_key": KEY})
USER_DATA = f"{API}/v3/appendix/user_data"
SERP = f"{API}/v3/serp/google/organic/live/advanced"
SEARCH_VOLUME = f"{API}/v3/keywords_data/google_ads/search_volume/live"
TASK_ID = "05291903-1535-0064-0000-b2e6429ff433"
NOT_AUTHORIZED = "You are not authorized to access this resource."
RATE_LIMITED = "The rate-limit per minute has been exceeded."
SERP_TASK = {
    "id": TASK_ID,
    "status_code": 20000,
    "status_message": "Ok.",
    "cost": 0.002,
    "result_count": 1,
    "result": [
        {
            "keyword": "durable workflows",
            "items_count": 1,
            "items": [
                {
                    "type": "organic",
                    "rank_group": 1,
                    "rank_absolute": 1,
                    "domain": "docs.dbos.dev",
                    "url": "https://docs.dbos.dev/",
                },
            ],
        },
    ],
}
SEARCH_VOLUME_TASK = {
    "id": "05291904-1535-0064-0000-c1d6a3b2e544",
    "status_code": 20000,
    "status_message": "Ok.",
    "cost": 0.05,
    "result_count": 2,
    "result": [
        {"keyword": "durable workflows", "search_volume": 320, "competition": "LOW", "cpc": 4.12},
        {"keyword": "agent apps", "search_volume": None, "competition": None, "cpc": None},
    ],
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: keyword_research
workflows:
  - name: search_volume
    runs: {onDemand: true}
    steps:
      - name: search_volume
        run: |
          curl -s -u "login:$DATAFORSEO_API_KEY" -H "Content-Type: application/json" \\
            -d '[{"keywords": ["agent apps"], "location_code": 2840, "language_code": "en"}]' \\
            https://api.dataforseo.com/v3/keywords_data/google_ads/search_volume/live
        secrets: [dataforseo.api_key]
"""


def answered(*tasks: dict, status_code: int = 20000, status_message: str = "Ok.") -> httpx.Response:
    """DataForSEO's answer to a request, with HTTP 200."""
    return httpx.Response(
        200,
        json={"status_code": status_code, "status_message": status_message, "tasks": list(tasks)},
    )


def refused(status: int, code: int, message: str) -> httpx.Response:
    """DataForSEO's answer to a request that it refuses with an HTTP status."""
    return httpx.Response(status, json={"status_code": code, "status_message": message})


@pytest.fixture
def dataforseo(declared_services):
    # No app of the suite uses DataForSEO, so only the tests that need it declare it.
    module = import_module("druks.services.dataforseo")
    service_registry.register(module.Dataforseo)
    return module


@pytest.fixture
def dataforseo_api(monkeypatch):
    """DataForSEO: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(dataforseo, monkeypatch):
    monkeypatch.setattr(dataforseo.Dataforseo, "get", AsyncMock(return_value=CARD))
    return await dataforseo.Dataforseo.get_client()


async def test_the_card_checks_the_api_login_and_password_with_the_user_data(
    dataforseo, dataforseo_api
):
    user_data = {
        "id": TASK_ID,
        "status_code": 20000,
        "status_message": "Ok.",
        "cost": 0,
        "result": [{"login": LOGIN, "timezone": "Europe/Kiev"}],
    }
    dataforseo_api.answers = [answered(user_data)]
    settings = dataforseo.Dataforseo.settings_model(login=LOGIN, api_key=KEY)

    assert await dataforseo.Dataforseo.verify(settings) == {}

    [request] = dataforseo_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(USER_DATA))
    assert request.headers["Authorization"] == AUTHORIZATION


async def test_the_card_refuses_credentials_that_dataforseo_does_not_accept(
    dataforseo, dataforseo_api
):
    dataforseo_api.answers = [refused(401, 40100, NOT_AUTHORIZED)]
    settings = dataforseo.Dataforseo.settings_model(login=LOGIN, api_key=KEY)

    with pytest.raises(ServiceConnectError) as raised:
        await dataforseo.Dataforseo.verify(settings)

    assert str(raised.value) == (
        f"DataForSEO answered GET {USER_DATA} with HTTP 401: 40100: {NOT_AUTHORIZED}"
    )


def test_the_card_authorizes_with_basic_of_the_api_login_and_the_api_key(dataforseo):
    assert dataforseo.Dataforseo.Authentication.get_authorization(CARD) == AUTHORIZATION


async def test_each_call_sends_dataforseo_one_task_and_returns_the_task(client, dataforseo_api):
    dataforseo_api.answers = [answered(SERP_TASK), answered(SEARCH_VOLUME_TASK)]

    serp = await client.get_google_organic_serp(
        "durable workflows", location_code=2840, language_code="en", depth=10, tag="weekly"
    )
    volume = await client.get_google_ads_search_volume(
        ["durable workflows", "agent apps"], location_code=2840, language_code="en"
    )

    assert (serp, volume) == (SERP_TASK, SEARCH_VOLUME_TASK)
    assert [(request.method, request.url) for request in dataforseo_api.requests] == [
        ("POST", httpx.URL(SERP)),
        ("POST", httpx.URL(SEARCH_VOLUME)),
    ]
    assert {request.headers["Authorization"] for request in dataforseo_api.requests} == {
        AUTHORIZATION
    }
    assert [json.loads(request.content) for request in dataforseo_api.requests] == [
        [
            {
                "keyword": "durable workflows",
                "location_code": 2840,
                "language_code": "en",
                "depth": 10,
                "tag": "weekly",
            }
        ],
        [
            {
                "keywords": ["durable workflows", "agent apps"],
                "location_code": 2840,
                "language_code": "en",
            }
        ],
    ]


async def test_a_search_that_finds_nothing_returns_its_task(client, dataforseo_api):
    nothing = {
        "id": TASK_ID,
        "status_code": 40102,
        "status_message": "No Search Results.",
        "result": None,
    }
    dataforseo_api.answers = [answered(nothing)]

    task = await client.get_google_organic_serp(
        "durable workflows", location_code=2840, language_code="en", depth=10
    )

    assert task == nothing


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (refused(402, 40200, "Payment Required."), "HTTP 402: 40200: Payment Required."),
        (
            answered(status_code=40202, status_message=RATE_LIMITED),
            f"HTTP 200: 40202: {RATE_LIMITED}",
        ),
        (
            answered(
                {
                    "id": TASK_ID,
                    "status_code": 40501,
                    "status_message": "Invalid Field: 'location_code'.",
                    "result": None,
                }
            ),
            f"HTTP 200: 40501: Invalid Field: 'location_code'. (task ID {TASK_ID})",
        ),
    ],
    ids=["no balance", "rate limit", "invalid location"],
)
async def test_a_refused_call_raises_the_status_of_dataforseo(
    dataforseo, client, dataforseo_api, answer, reason
):
    dataforseo_api.answers = [answer]

    with pytest.raises(dataforseo.DataforseoError) as raised:
        await client.get_google_organic_serp(
            "durable workflows", location_code=2840, language_code="en", depth=10
        )

    assert str(raised.value) == f"DataForSEO answered POST {SERP} with {reason}"


def test_a_step_of_an_app_file_takes_the_api_key_of_dataforseo(dataforseo, tmp_path):
    app_file = tmp_path / "keyword_research.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
