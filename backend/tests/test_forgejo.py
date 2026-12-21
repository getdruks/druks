import logging
from importlib import import_module
from types import SimpleNamespace

import httpx
import pytest
from druks.registry import service_registry
from druks.services import ServiceConnectError
from pydantic import ValidationError

HOST = "git.example.com"
API = f"https://{HOST}/api/v1"
TOKEN = "secret-forgejo-token"


@pytest.fixture
def forgejo(declared_services):
    # No app of the suite uses Forgejo, so only the tests that need it declare it.
    module = import_module("druks.services.forgejo")
    service_registry.register(module.Forgejo)
    return module


@pytest.fixture
def forgejo_api(monkeypatch):
    """Forgejo: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def settings(forgejo):
    return forgejo.Forgejo.settings_model(api_key=TOKEN, host=HOST)


@pytest.mark.parametrize(
    "host", ["https://git.example.com", "git.example.com/forgejo", "git.example.com:3000"]
)
def test_the_card_takes_a_host_name_only(forgejo, host):
    with pytest.raises(ValidationError, match="must be a host name"):
        forgejo.Forgejo.settings_model(api_key=TOKEN, host=host)


async def test_the_card_names_the_user_of_the_token(settings, forgejo, forgejo_api):
    forgejo_api.answers = [httpx.Response(200, json={"id": 3, "login": "druks"})]

    assert await forgejo.Forgejo.verify(settings) == {"login": "druks"}

    [request] = forgejo_api.requests
    assert (request.method, request.url) == ("GET", httpx.URL(f"{API}/user"))
    assert request.headers["Authorization"] == f"token {TOKEN}"


async def test_the_card_refuses_a_token_that_forgejo_does_not_accept(
    settings, forgejo, forgejo_api
):
    forgejo_api.answers = [httpx.Response(401, json={"message": "user does not exist"})]

    with pytest.raises(ServiceConnectError) as raised:
        await forgejo.Forgejo.verify(settings)

    assert str(raised.value) == (
        f"Forgejo answered GET {API}/user with HTTP 401: user does not exist"
    )


async def test_the_card_refuses_a_token_when_forgejo_gives_no_answer(
    settings, forgejo, monkeypatch, caplog
):
    async def fail(self, request):
        raise httpx.ConnectError("Name or service not known")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await forgejo.Forgejo.verify(settings)

    assert str(raised.value) == "Druks could not reach Forgejo. Try again."
    assert TOKEN not in caplog.text
