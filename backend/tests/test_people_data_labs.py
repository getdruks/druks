import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError

API = "https://api.peopledatalabs.com/v5"
KEY = "secret-people-data-labs-key"
PERSON = {
    "status": 200,
    "likelihood": 6,
    "matched": ["email", "company"],
    "data": {
        "id": "vX3kQ9pLm2RtYw7NbC4dEf_0000",
        "full_name": "ana lima",
        "job_title": "head of operations",
        "job_company_name": "acme",
        "linkedin_url": None,
    },
}
COMPANY = {
    "status": 200,
    "id": "Zq8RtY2wLp5mNx7Kc3VbHj9Df4Ga",
    "name": "acme",
    "website": "acme.example",
    "size": "51-200",
    "industry": None,
    "likelihood": 8,
}
APP_FILE = """
apiVersion: druks/v1
kind: App
name: enrichment
workflows:
  - name: enrich_company
    runs: {onDemand: true}
    steps:
      - name: enrich
        run: |
          curl -s -G https://api.peopledatalabs.com/v5/company/enrich \\
            -H "X-Api-Key: $PEOPLE_DATA_LABS_API_KEY" \\
            --data-urlencode "website=acme.example" \\
            --data-urlencode "min_likelihood=6"
        secrets: [people_data_labs.api_key]
"""


def refused(status: int, error_type: str, message: str) -> httpx.Response:
    """People Data Labs' error JSON."""
    return httpx.Response(
        status, json={"status": status, "error": {"type": error_type, "message": message}}
    )


@pytest.fixture
def people_data_labs(declared_services):
    # No app of the suite uses People Data Labs, so only the tests that need it declare it.
    module = import_module("druks.services.people_data_labs")
    service_registry.register(module.PeopleDataLabs)
    return module


@pytest.fixture
def people_data_labs_api(monkeypatch):
    """People Data Labs: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(people_data_labs, monkeypatch):
    card = SimpleNamespace(identity={}, secrets={"api_key": KEY})
    monkeypatch.setattr(people_data_labs.PeopleDataLabs, "get", AsyncMock(return_value=card))
    return await people_data_labs.PeopleDataLabs.get_client()


async def test_the_card_checks_the_key_with_the_autocomplete_api(
    people_data_labs, people_data_labs_api
):
    suggestions = {
        "data": [{"name": "united states", "count": 120000000, "meta": {}}],
        "fields": ["location_country"],
        "status": 200,
    }
    people_data_labs_api.answers = [httpx.Response(200, json=suggestions)]
    service = people_data_labs.PeopleDataLabs

    assert await service.verify(service.settings_model(api_key=KEY)) == {}

    [request] = people_data_labs_api.requests
    assert (request.method, request.url) == (
        "GET",
        httpx.URL(f"{API}/autocomplete", params={"field": "country", "text": "united", "size": 1}),
    )
    assert request.headers["X-Api-Key"] == KEY


async def test_the_card_refuses_a_key_that_people_data_labs_does_not_accept(
    people_data_labs, people_data_labs_api
):
    people_data_labs_api.answers = [
        refused(401, "authentication_error", "The request contained a missing or invalid key")
    ]
    service = people_data_labs.PeopleDataLabs

    with pytest.raises(ServiceConnectError) as raised:
        await service.verify(service.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"People Data Labs answered GET {API}/autocomplete with HTTP 401: authentication_error: "
        "The request contained a missing or invalid key"
    )


async def test_the_card_refuses_a_key_when_people_data_labs_gives_no_answer(
    people_data_labs, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)
    service = people_data_labs.PeopleDataLabs

    with pytest.raises(ServiceConnectError) as raised:
        await service.verify(service.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach People Data Labs. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_people_data_labs_its_parameters_with_the_api_key(
    client, people_data_labs_api
):
    person = {
        "email": "ana.lima@acme.example",
        "company": ["Acme", "acme.example"],
        "required": "job_title AND experience",
        "data_include": "id,full_name,job_title,job_company_name,linkedin_url",
        "include_if_matched": True,
    }
    company = {"website": "acme.example", "data_include": "id,name,website,size,industry"}
    people_data_labs_api.answers = [
        httpx.Response(200, json=PERSON),
        httpx.Response(200, json=COMPANY),
    ]

    assert await client.enrich_person(person, min_likelihood=6) == PERSON
    assert await client.enrich_company(company, min_likelihood=8) == COMPANY

    assert [(request.method, request.url) for request in people_data_labs_api.requests] == [
        ("GET", httpx.URL(f"{API}/person/enrich", params={**person, "min_likelihood": 6})),
        ("GET", httpx.URL(f"{API}/company/enrich", params={**company, "min_likelihood": 8})),
    ]
    assert {request.headers["X-Api-Key"] for request in people_data_labs_api.requests} == {KEY}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            refused(404, "not_found", "No records were found matching your request"),
            "HTTP 404: not_found: No records were found matching your request",
        ),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "HTTP 502: Bad Gateway"),
    ],
    ids=["no match", "answer with no json"],
)
async def test_a_refused_call_raises_the_status_and_the_message_of_people_data_labs(
    people_data_labs, client, people_data_labs_api, answer, reason
):
    people_data_labs_api.answers = [answer]

    with pytest.raises(people_data_labs.PeopleDataLabsError) as raised:
        await client.enrich_person({"email": "ana.lima@acme.example"}, min_likelihood=6)

    assert str(raised.value) == f"People Data Labs answered GET {API}/person/enrich with {reason}"
    assert raised.value.status_code == answer.status_code


def test_a_step_of_an_app_file_takes_the_api_key_of_people_data_labs(people_data_labs, tmp_path):
    app_file = tmp_path / "enrichment.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
