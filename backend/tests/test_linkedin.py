import json
import logging
from importlib import import_module
from types import SimpleNamespace

import httpx
import pytest
from conftest import connect_service, set_endpoint
from druks.registry import service_registry
from druks.services import OauthExchangeError

API = "https://api.linkedin.com/rest"
TOKEN = "AQX-linkedin-access-token"
PAGE = "urn:li:organization:2414183"
ADMINISTRATOR = "urn:li:person:A839rocZ"
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "LinkedIn-Version": "202611",
    "X-Restli-Protocol-Version": "2.0.0",
}


def roles(*organizations: str) -> httpx.Response:
    elements = [
        {
            "role": "ADMINISTRATOR",
            "organization": organization,
            "roleAssignee": ADMINISTRATOR,
            "state": "APPROVED",
        }
        for organization in organizations
    ]
    return httpx.Response(200, json={"elements": elements, "paging": {"start": 0, "count": 10}})


@pytest.fixture
async def linkedin(declared_services, druks_db):
    # No app of the suite uses LinkedIn, so only the tests that need it declare it.
    service = import_module("druks.services.linkedin").Linkedin
    service_registry.register(service)
    await connect_service(
        "linkedin",
        identity={"application_id": "212345678", "organization_id": "2414183", "client_id": "78x"},
        secrets={"client_secret": "WPL_AP1.k3yS3cr3t"},
    )
    set_endpoint("https://druks.example")
    return service


@pytest.fixture
def linkedin_api(monkeypatch):
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


async def test_the_install_subscribes_the_page_as_the_administrator_who_approved_it(
    linkedin, linkedin_api, druks_db
):
    # The roles of the member can leave out the Page. LinkedIn checks the role when it subscribes.
    linkedin_api.answers = [roles("urn:li:organization:5515715"), httpx.Response(201)]

    await linkedin.install(druks_db, {"access_token": TOKEN})

    acls, subscription = linkedin_api.requests
    assert (acls.method, acls.url) == (
        "GET",
        httpx.URL(
            f"{API}/organizationAcls",
            params={"q": "roleAssignee", "role": "ADMINISTRATOR", "state": "APPROVED"},
        ),
    )
    assert (subscription.method, subscription.url.raw_path.decode()) == (
        "PUT",
        "/rest/eventSubscriptions/("
        "developerApplication:urn%3Ali%3AdeveloperApplication%3A212345678,"
        "user:urn%3Ali%3Aperson%3AA839rocZ,"
        "entity:urn%3Ali%3Aorganization%3A2414183,"
        "eventType:ORGANIZATION_SOCIAL_ACTION_NOTIFICATIONS)",
    )
    assert json.loads(subscription.content) == {
        "webhook": "https://druks.example/_external/linkedin/events/"
    }
    for request in linkedin_api.requests:
        assert {name: request.headers[name] for name in HEADERS} == HEADERS
    assert await linkedin.get_access_token() == TOKEN


async def test_the_install_fails_and_keeps_no_grant_when_linkedin_refuses_the_subscription(
    linkedin, linkedin_api, druks_db
):
    refused = {"status": 403, "serviceErrorCode": 100, "message": "Not enough permissions"}
    linkedin_api.answers = [roles(PAGE), httpx.Response(403, json=refused)]

    with pytest.raises(OauthExchangeError) as raised:
        await linkedin.install(druks_db, {"access_token": TOKEN})

    assert str(raised.value) == (
        "OAuth exchange for 'linkedin' failed: LinkedIn answered PUT "
        f"{API}/eventSubscriptions/(developerApplication:urn%3Ali%3AdeveloperApplication%3A"
        "212345678,user:urn%3Ali%3Aperson%3AA839rocZ,entity:urn%3Ali%3Aorganization%3A2414183,"
        "eventType:ORGANIZATION_SOCIAL_ACTION_NOTIFICATIONS) with HTTP 403: Not enough "
        "permissions. Connect it again."
    )
    assert not await linkedin.get_grant()


async def test_the_install_fails_when_the_member_administers_no_page(
    linkedin, linkedin_api, druks_db
):
    linkedin_api.answers = [roles()]

    with pytest.raises(OauthExchangeError) as raised:
        await linkedin.install(druks_db, {"access_token": TOKEN})

    assert str(raised.value) == (
        "OAuth exchange for 'linkedin' failed: the member who approved the install is not an "
        "administrator of a Page. Approve the install as an administrator of the Page "
        "urn:li:organization:2414183. Connect it again."
    )
    assert len(linkedin_api.requests) == 1


async def test_the_install_fails_when_linkedin_gives_no_answer(
    linkedin, druks_db, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a token with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(OauthExchangeError) as raised:
        await linkedin.install(druks_db, {"access_token": TOKEN})

    assert str(raised.value) == (
        "OAuth exchange for 'linkedin' failed: Druks could not reach LinkedIn. Connect it again."
    )
    assert "LocalProtocolError" in caplog.text
    assert TOKEN not in caplog.text
