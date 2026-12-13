import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError
from pydantic import ValidationError

COMPANY = "https://acme.pipedrive.com"
API = f"{COMPANY}/api/v2"
TOKEN = "secret-pipedrive-token"
USER = {
    "id": 7,
    "name": "Ana Lima",
    "email": "ana@acme.example",
    "company_id": 54235233,
    "company_name": "Acme",
    "company_domain": "acme",
}
ANA = {"result_score": 0.92, "item": {"id": 101, "type": "person", "name": "Ana Lima"}}
BO = {"result_score": 0.31, "item": {"id": 102, "type": "person", "name": "Bo Berg"}}
ACME = {"result_score": 0.88, "item": {"id": 201, "type": "organization", "name": "Acme"}}
PERSON = {
    "id": 101,
    "name": "Ana Lima",
    "org_id": 201,
    "emails": [{"value": "ana@example.com", "primary": True, "label": "work"}],
}
ORGANIZATION = {"id": 201, "name": "Acme", "owner_id": 7}
DEAL = {"id": 301, "title": "Acme renewal", "person_id": 101, "org_id": 201, "stage_id": 2}
ACTIVITY = {"id": 401, "subject": "Intro call", "type": "call", "deal_id": 301}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: pipeline
workflows:
  - name: read_deal
    runs: {onDemand: true}
    steps:
      - name: read
        run: |
          curl -s "https://$PIPEDRIVE_COMPANY_DOMAIN.pipedrive.com/api/v2/deals/301" \\
            -H "x-api-token: $PIPEDRIVE_API_KEY"
        secrets: [pipedrive.api_key]
"""


def found(*items, next_cursor=None) -> httpx.Response:
    """One page of a search of Pipedrive."""
    page = {
        "success": True,
        "data": {"items": list(items)},
        "additional_data": {"next_cursor": next_cursor},
    }
    return httpx.Response(200, json=page)


def answered(data) -> httpx.Response:
    """Pipedrive's answer that holds ``data``."""
    return httpx.Response(200, json={"success": True, "data": data})


@pytest.fixture
def pipedrive(declared_services):
    # No app of the suite uses Pipedrive, so only the tests that need it declare it.
    module = import_module("druks.services.pipedrive")
    service_registry.register(module.Pipedrive)
    return module


@pytest.fixture
def pipedrive_api(monkeypatch):
    """Pipedrive: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def settings(pipedrive):
    return pipedrive.Pipedrive.settings_model(company_domain="acme", api_key=TOKEN)


@pytest.fixture
async def client(pipedrive, monkeypatch):
    card = SimpleNamespace(identity={"company_domain": "acme"}, secrets={"api_key": TOKEN})
    monkeypatch.setattr(pipedrive.Pipedrive, "get", AsyncMock(return_value=card))
    return await pipedrive.Pipedrive.get_client()


@pytest.mark.parametrize(
    "company_domain",
    ["https://acme.pipedrive.com", "evil.example#"],
    ids=["address", "other host"],
)
def test_the_card_refuses_a_company_domain_that_is_not_one_name(pipedrive, company_domain):
    with pytest.raises(ValidationError, match="The company domain is the name before"):
        pipedrive.Pipedrive.settings_model(company_domain=company_domain, api_key=TOKEN)


async def test_the_card_names_the_company_and_the_user_of_the_api_token(
    pipedrive, settings, pipedrive_api
):
    pipedrive_api.answers = [answered(USER)]

    assert await pipedrive.Pipedrive.verify(settings) == {
        "company_name": "Acme",
        "email": "ana@acme.example",
    }

    [request] = pipedrive_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{COMPANY}/api/v1/users/me")
    assert request.headers["x-api-token"] == TOKEN


async def test_the_card_refuses_a_token_that_pipedrive_does_not_accept(
    pipedrive, settings, pipedrive_api
):
    refused = {"success": False, "error": "unauthorized access", "errorCode": 401}
    pipedrive_api.answers = [httpx.Response(401, json=refused)]

    with pytest.raises(ServiceConnectError) as raised:
        await pipedrive.Pipedrive.verify(settings)

    assert str(raised.value) == (
        f"Pipedrive answered GET {COMPANY}/api/v1/users/me with HTTP 401: unauthorized access"
    )


async def test_the_card_refuses_a_token_of_another_company_domain(
    pipedrive, settings, pipedrive_api
):
    pipedrive_api.answers = [answered({**USER, "company_domain": "globex"})]

    with pytest.raises(ServiceConnectError) as raised:
        await pipedrive.Pipedrive.verify(settings)

    assert str(raised.value) == (
        "This API token belongs to the company domain globex. Enter globex as the company domain."
    )


async def test_the_card_refuses_a_token_when_pipedrive_gives_no_answer(
    pipedrive, settings, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await pipedrive.Pipedrive.verify(settings)

    assert str(raised.value) == (
        "Druks could not reach Pipedrive. Check the company domain, and try again."
    )
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text


async def test_each_call_sends_pipedrive_its_json_with_the_api_token(client, pipedrive_api):
    by_email = {"fields": "email", "exact_match": True}
    deal = {"title": "Acme renewal", "person_id": 101, "org_id": 201, "stage_id": 2}
    won = {"status": "won"}
    activity = {
        "subject": "Intro call",
        "type": "call",
        "deal_id": 301,
        "participants": [{"person_id": 101, "primary": True}],
    }
    pipedrive_api.answers = [
        found(ANA),
        found(ACME),
        answered(PERSON),
        answered(ORGANIZATION),
        answered(DEAL),
        answered({**DEAL, **won}),
        answered(ACTIVITY),
    ]

    assert await client.search_persons("ana@example.com", by_email) == [ANA]
    assert await client.search_organizations("Acme") == [ACME]
    assert await client.get_person(101) == PERSON
    # An id from outside, such as the text of a form, stays in its own segment of the path.
    assert await client.get_organization("201/../users") == ORGANIZATION
    assert await client.create_deal(deal) == DEAL
    assert await client.update_deal(301, won) == {**DEAL, **won}
    assert await client.create_activity(activity) == ACTIVITY

    assert [(request.method, request.url) for request in pipedrive_api.requests] == [
        (
            "GET",
            httpx.URL(
                f"{API}/persons/search",
                params={**by_email, "term": "ana@example.com", "limit": 100},
            ),
        ),
        ("GET", httpx.URL(f"{API}/organizations/search", params={"term": "Acme", "limit": 100})),
        ("GET", httpx.URL(f"{API}/persons/101")),
        ("GET", httpx.URL(f"{API}/organizations/201%2F..%2Fusers")),
        ("POST", httpx.URL(f"{API}/deals")),
        ("PATCH", httpx.URL(f"{API}/deals/301")),
        ("POST", httpx.URL(f"{API}/activities")),
    ]
    assert {request.headers["x-api-token"] for request in pipedrive_api.requests} == {TOKEN}
    *_, created, updated, logged = pipedrive_api.requests
    assert [json.loads(request.content) for request in (created, updated, logged)] == [
        deal,
        won,
        activity,
    ]


async def test_a_search_follows_next_cursor_until_pipedrive_gives_none(client, pipedrive_api):
    pipedrive_api.answers = [found(ANA, next_cursor="cursor-2"), found(BO)]

    assert await client.search_persons("example.com") == [ANA, BO]

    assert [request.url for request in pipedrive_api.requests] == [
        httpx.URL(f"{API}/persons/search", params={"term": "example.com", "limit": 100}),
        httpx.URL(
            f"{API}/persons/search",
            params={"term": "example.com", "limit": 100, "cursor": "cursor-2"},
        ),
    ]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            httpx.Response(
                403,
                json={
                    "success": False,
                    "error": "You do not have permissions to do this.",
                    "error_info": "Please check developers.pipedrive.com",
                    "data": None,
                    "additional_data": None,
                },
            ),
            "HTTP 403: You do not have permissions to do this.",
        ),
        (
            httpx.Response(403, text="<html>This error is produced by Cloudflare.</html>"),
            "HTTP 403: Forbidden",
        ),
    ],
    ids=["no permission", "after the rate limit"],
)
async def test_a_refused_call_raises_the_error_of_pipedrive(
    pipedrive, client, pipedrive_api, answer, reason
):
    pipedrive_api.answers = [answer]

    with pytest.raises(pipedrive.PipedriveError) as raised:
        await client.update_deal(301, {"stage_id": 999})

    assert str(raised.value) == f"Pipedrive answered PATCH {API}/deals/301 with {reason}"


def test_a_step_of_an_app_file_takes_the_api_token_of_pipedrive(pipedrive, tmp_path):
    app_file = tmp_path / "pipeline.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
