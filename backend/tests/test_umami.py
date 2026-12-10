import json
import uuid
from types import SimpleNamespace
from unittest import mock

import httpx
import pytest
from druks.services import ResourceError
from druks.services.exceptions import ServiceConnectError
from druks.services.umami import Umami
from pydantic import ValidationError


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
