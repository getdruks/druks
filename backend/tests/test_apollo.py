import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.manifests.check import check_manifests
from druks.registry import service_registry
from druks.services import ServiceConnectError

API = "https://api.apollo.io/api/v1"
KEY = "secret-apollo-api-key"
PEOPLE_SEARCH = f"{API}/mixed_people/api_search"
COMPANY_SEARCH = f"{API}/mixed_companies/search"
PERSON = {
    "id": "67bdafd0c3a4c50001bbd7c2",
    "first_name": "Ana",
    "last_name_obfuscated": "Li***a",
    "title": "Head of Sales",
    "has_email": True,
    "has_direct_phone": "Yes",
    "organization": {"name": "Acme", "has_industry": True, "has_employee_count": True},
}
ACME = {
    "id": "5e66b6381e05b4008c8331b8",
    "name": "Acme",
    "website_url": "http://www.acme.example",
    "primary_domain": "acme.example",
}
INVALID_KEY = (
    "Invalid API key. See https://docs.apollo.io/reference/authentication for how to authenticate."
)
ACCESS_DENIED = "Your team is not permitted to call this endpoint."
RATE_LIMITED = "You have made more API requests than your plan allows in this time window."
PAID_PLANS = "This endpoint is only available to Apollo users on paid plans."
APP_FILE = """
apiVersion: druks/v1
kind: App
name: prospects
workflows:
  - name: find_people
    runs: {onDemand: true}
    steps:
      - name: search
        run: |
          curl -s -X POST -H "x-api-key: $APOLLO_API_KEY" \\
            "https://api.apollo.io/api/v1/mixed_people/api_search?q_keywords=sales&per_page=5"
        secrets: [apollo.api_key]
"""


def refused(status: int, code: str, message: str) -> httpx.Response:
    """Apollo's error JSON, with its ``error_details``."""
    details = {"code": code, "message": message, "suggestions": [], "context": {}}
    return httpx.Response(status, json={"error_details": details})


@pytest.fixture
def apollo(declared_services):
    # No app of the suite uses Apollo, so only the tests that need it declare it.
    module = import_module("druks.services.apollo")
    service_registry.register(module.Apollo)
    return module


@pytest.fixture
def apollo_api(monkeypatch):
    """Apollo: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
async def client(apollo, monkeypatch):
    card = SimpleNamespace(identity={"email": "ana@acme.example"}, secrets={"api_key": KEY})
    monkeypatch.setattr(apollo.Apollo, "get", AsyncMock(return_value=card))
    return await apollo.Apollo.get_client()


async def test_the_card_names_the_user_that_the_api_key_acts_as(apollo, apollo_api):
    profile = {
        "id": "66c8db577ed7f201b25c0eef",
        "team_id": "6095a710bd01d100a506d4ac",
        "first_name": "Ana",
        "last_name": "Lima",
        "title": "Founder",
        "email": "ana@acme.example",
    }
    apollo_api.answers = [httpx.Response(200, json=profile)]

    assert await apollo.Apollo.verify(apollo.Apollo.settings_model(api_key=KEY)) == {
        "email": "ana@acme.example"
    }

    [request] = apollo_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{API}/users/api_profile")
    assert request.headers["x-api-key"] == KEY


async def test_the_card_refuses_a_key_that_apollo_does_not_accept(apollo, apollo_api):
    # Until 2027-02-16, Apollo also sends its legacy error beside error_details.
    invalid = {
        "error": INVALID_KEY,
        "error_details": {
            "code": "AUTH.AUTHENTICATION.API_KEY_INVALID",
            "message": "This API key is not valid.",
            "suggestions": [{"label": "Send a valid API key in the X-Api-Key header"}],
            "context": {},
        },
    }
    apollo_api.answers = [httpx.Response(401, json=invalid)]

    with pytest.raises(ServiceConnectError) as raised:
        await apollo.Apollo.verify(apollo.Apollo.settings_model(api_key=KEY))

    assert str(raised.value) == (
        f"Apollo answered GET {API}/users/api_profile with HTTP 401: "
        "AUTH.AUTHENTICATION.API_KEY_INVALID: This API key is not valid."
    )


async def test_the_card_refuses_a_key_when_apollo_gives_no_answer(apollo, monkeypatch, caplog):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await apollo.Apollo.verify(apollo.Apollo.settings_model(api_key=KEY))

    assert str(raised.value) == "Druks could not reach Apollo. Try again."
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


@pytest.mark.parametrize(
    "option", ["reveal_phone_number", "run_waterfall_email", "run_waterfall_phone"]
)
async def test_person_identifiers_cannot_request_paid_options(apollo, client, apollo_api, option):
    with pytest.raises(apollo.ApolloError, match="identifier"):
        await client.enrich_person({"id": PERSON["id"], option: True}, reveal_personal_emails=False)

    assert not apollo_api.requests


async def test_each_call_sends_apollo_its_parameters_with_the_api_key(client, apollo_api):
    filters = {
        "person_titles[]": ["head of sales", "vp sales"],
        "include_similar_titles": False,
        "q_organization_domains_list[]": ["acme.example"],
    }
    by_name = {"q_organization_name": "Acme"}
    people = {"total_entries": 1, "people": [PERSON]}
    companies = {
        "pagination": {"page": 2, "per_page": 10, "total_entries": 11, "total_pages": 2},
        "accounts": [],
        "organizations": [ACME],
    }
    match = {
        "person": {
            "id": PERSON["id"],
            "name": "Ana Lima",
            "email": "ana@acme.example",
            "email_status": "verified",
            "organization_id": ACME["id"],
            "match_confidence": "high",
        },
        "request_id": 718432950164203887,
        "request_id_str": "718432950164203887",
    }
    apollo_api.answers = [
        httpx.Response(200, json=people),
        httpx.Response(200, json=companies),
        httpx.Response(200, json=match),
        httpx.Response(200, json={"organization": ACME}),
    ]

    assert await client.search_people(filters, per_page=5) == people
    assert await client.search_organizations(by_name, per_page=10, page=2) == companies
    assert await client.enrich_person({"id": PERSON["id"]}, reveal_personal_emails=False) == match
    assert await client.enrich_organization({"domain": "acme.example"}) == {"organization": ACME}

    assert [(request.method, request.url) for request in apollo_api.requests] == [
        ("POST", httpx.URL(PEOPLE_SEARCH, params={**filters, "page": 1, "per_page": 5})),
        ("POST", httpx.URL(COMPANY_SEARCH, params={**by_name, "page": 2, "per_page": 10})),
        (
            "POST",
            httpx.URL(
                f"{API}/people/match",
                params={"id": PERSON["id"], "reveal_personal_emails": False},
            ),
        ),
        ("GET", httpx.URL(f"{API}/organizations/enrich", params={"domain": "acme.example"})),
    ]
    assert {request.headers["x-api-key"] for request in apollo_api.requests} == {KEY}


@pytest.mark.parametrize(
    ("answer", "code", "reason"),
    [
        (
            refused(403, "AUTH.AUTHORIZATION.ENDPOINT_ACCESS_DENIED", ACCESS_DENIED),
            "AUTH.AUTHORIZATION.ENDPOINT_ACCESS_DENIED",
            f"AUTH.AUTHORIZATION.ENDPOINT_ACCESS_DENIED: {ACCESS_DENIED}",
        ),
        (
            refused(429, "USAGE.RATE_LIMIT.API_RATE_LIMIT_EXCEEDED", RATE_LIMITED),
            "USAGE.RATE_LIMIT.API_RATE_LIMIT_EXCEEDED",
            f"USAGE.RATE_LIMIT.API_RATE_LIMIT_EXCEEDED: {RATE_LIMITED}",
        ),
        (httpx.Response(403, json={"message": PAID_PLANS}), "", PAID_PLANS),
        (httpx.Response(422, json={"error": "Invalid parameters"}), "", "Invalid parameters"),
        (httpx.Response(502, text="<html>Bad gateway</html>"), "", "Bad Gateway"),
    ],
    ids=[
        "endpoint that the key does not name",
        "rate limit",
        "plan with no access",
        "error with no details",
        "answer with no json",
    ],
)
async def test_a_refused_call_raises_the_status_and_the_code_of_apollo(
    apollo, client, apollo_api, answer, code, reason
):
    apollo_api.answers = [answer]

    with pytest.raises(apollo.ApolloError) as raised:
        await client.search_organizations({"q_organization_name": "Acme"}, per_page=10)

    assert str(raised.value) == (
        f"Apollo answered POST {COMPANY_SEARCH} with HTTP {answer.status_code}: {reason}"
    )
    assert (raised.value.status_code, raised.value.code) == (answer.status_code, code)


def test_a_step_of_an_app_file_takes_the_api_key_of_apollo(apollo, tmp_path):
    app_file = tmp_path / "prospects.yaml"
    app_file.write_text(APP_FILE)

    check_manifests([app_file])
