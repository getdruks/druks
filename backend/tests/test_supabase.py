import json
import logging
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.registry import service_registry
from druks.services import ServiceConnectError
from pydantic import ValidationError

PROJECT = "https://abcdefghijklmnopqrst.supabase.co"
KEY = "sb_secret_druks-smoke"
# A name with a space and a #. Unencoded, the # would end the path.
TABLE = "Leads #2"
TABLE_URL = f"{PROJECT}/rest/v1/Leads%20%232"
# A name with a space, a # and a letter that is not ASCII, in a folder.
OBJECT = "leads/Relatório #2.csv"
OBJECT_URL = f"{PROJECT}/storage/v1/object/druks-smoke/leads/Relat%C3%B3rio%20%232.csv"
ANA = {"id": 1, "name": "Ana Lima", "email": "ana@example.com"}
BEA = {"id": 2, "name": "Bea Costa", "email": "bea@example.com"}
CAIO = {"id": 3, "name": "Caio Reis", "email": "caio@example.com"}
STORED = {"Id": "5f1c2a9e-8d3b-4c7a-9e21-0b6f4d2c1a7e", "Key": f"druks-smoke/{OBJECT}"}


@pytest.fixture
def supabase(declared_services):
    # No app of the suite uses Supabase, so only the tests that need it declare it.
    module = import_module("druks.services.supabase")
    service_registry.register(module.Supabase)
    return module


@pytest.fixture
def supabase_api(monkeypatch):
    """Supabase: each request takes the next of ``answers``."""
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def settings(supabase):
    return supabase.Supabase.settings_model(url=PROJECT, api_key=KEY)


@pytest.fixture
async def client(supabase, monkeypatch):
    card = SimpleNamespace(identity={"url": PROJECT}, secrets={"api_key": KEY})
    monkeypatch.setattr(supabase.Supabase, "get", AsyncMock(return_value=card))
    return await supabase.Supabase.get_client()


def test_the_card_keeps_the_https_origin_of_the_project(supabase):
    settings = supabase.Supabase.settings_model(url=f" {PROJECT}/ ", api_key=KEY)

    assert settings.url == PROJECT


@pytest.mark.parametrize(
    "url",
    [
        "http://abcdefghijklmnopqrst.supabase.co",
        f"{PROJECT}/rest/v1/",
        f"{PROJECT}?apikey=sb_publishable_1",
        f"{PROJECT}@evil.example",
    ],
    ids=["http", "path", "query", "user"],
)
def test_the_card_refuses_an_address_that_is_not_the_https_origin_of_a_project(supabase, url):
    with pytest.raises(ValidationError, match="The Project URL must be https://"):
        supabase.Supabase.settings_model(url=url, api_key=KEY)


async def test_the_card_checks_the_key_at_the_root_of_the_data_api(
    supabase, settings, supabase_api
):
    supabase_api.answers = [httpx.Response(200, json={"swagger": "2.0", "paths": {}})]

    assert await supabase.Supabase.verify(settings) == {}

    [request] = supabase_api.requests
    assert (request.method, str(request.url)) == ("GET", f"{PROJECT}/rest/v1/")


async def test_the_card_refuses_a_key_that_supabase_does_not_accept(
    supabase, settings, supabase_api
):
    refused = {
        "message": "Invalid API key",
        "hint": "Double check your Supabase `anon` or `service_role` API key.",
    }
    supabase_api.answers = [httpx.Response(401, json=refused)]

    with pytest.raises(ServiceConnectError) as raised:
        await supabase.Supabase.verify(settings)

    assert str(raised.value) == (
        f"Supabase answered GET {PROJECT}/rest/v1/ with HTTP 401: Invalid API key: Double "
        "check your Supabase `anon` or `service_role` API key."
    )


async def test_the_card_refuses_a_key_when_supabase_gives_no_answer(
    supabase, settings, monkeypatch, caplog
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{KEY}\\n'")

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceConnectError) as raised:
        await supabase.Supabase.verify(settings)

    assert str(raised.value) == (
        "Druks could not reach the Supabase project. Check the Project URL, and try again."
    )
    assert "LocalProtocolError" in caplog.text
    assert KEY not in caplog.text


async def test_each_call_sends_supabase_its_json_with_the_secret_key(client, supabase_api):
    content = b"name,email\nAna Lima,ana@example.com\n"
    supabase_api.answers = [
        httpx.Response(200, json=[ANA]),
        httpx.Response(201, json=[BEA]),
        httpx.Response(201, json=[ANA]),
        httpx.Response(200, json=[{**ANA, "name": "Ana"}]),
        httpx.Response(200, json=STORED),
        httpx.Response(200, json=STORED),
        httpx.Response(200, content=content),
    ]

    newest = {"select": "id,name,email", "order": "id.desc", "limit": 1}
    assert await client.select(TABLE, newest) == [ANA]
    assert await client.insert(TABLE, [BEA]) == [BEA]
    assert await client.insert(TABLE, [ANA], on_conflict="email") == [ANA]
    assert await client.update(TABLE, {"email": "eq.ana@example.com"}, {"name": "Ana"}) == [
        {**ANA, "name": "Ana"}
    ]
    assert await client.upload("druks-smoke", OBJECT, content, "text/csv") == STORED
    assert await client.upload("druks-smoke", OBJECT, content, "text/csv", upsert=False) == STORED
    assert await client.download("druks-smoke", OBJECT) == content

    assert [(request.method, request.url) for request in supabase_api.requests] == [
        ("GET", httpx.URL(TABLE_URL, params=newest)),
        ("POST", httpx.URL(TABLE_URL)),
        ("POST", httpx.URL(TABLE_URL, params={"on_conflict": "email"})),
        ("PATCH", httpx.URL(TABLE_URL, params={"email": "eq.ana@example.com"})),
        ("POST", httpx.URL(OBJECT_URL)),
        ("POST", httpx.URL(OBJECT_URL)),
        ("GET", httpx.URL(OBJECT_URL)),
    ]
    assert {
        (request.headers["apikey"], request.headers["Authorization"])
        for request in supabase_api.requests
    } == {(KEY, f"Bearer {KEY}")}
    _, inserted, upserted, updated, replaced, uploaded, _ = supabase_api.requests
    assert [request.headers.get("Prefer") for request in (inserted, upserted, updated)] == [
        "return=representation",
        "return=representation,resolution=merge-duplicates",
        "return=representation",
    ]
    assert [json.loads(request.content) for request in (inserted, upserted, updated)] == [
        [BEA],
        [ANA],
        {"name": "Ana"},
    ]
    assert [
        (request.headers["Content-Type"], request.headers["x-upsert"], request.content)
        for request in (replaced, uploaded)
    ] == [("text/csv", "true", content), ("text/csv", "false", content)]


async def test_a_select_without_limit_asks_for_the_rows_after_each_answer(client, supabase_api):
    supabase_api.answers = [
        httpx.Response(200, json=[ANA, BEA]),
        httpx.Response(200, json=[CAIO]),
        httpx.Response(200, json=[]),
    ]

    assert await client.select(TABLE, {"order": "id"}) == [ANA, BEA, CAIO]

    assert [request.url for request in supabase_api.requests] == [
        httpx.URL(TABLE_URL, params={"order": "id", "offset": offset}) for offset in (0, 2, 3)
    ]


@pytest.mark.parametrize(
    ("call", "request_line", "answer", "reason"),
    [
        (
            lambda client: client.select("leeds"),
            f"GET {PROJECT}/rest/v1/leeds",
            httpx.Response(
                404,
                json={
                    "code": "PGRST205",
                    "details": None,
                    "hint": "Perhaps you meant the table 'public.leads'",
                    "message": "Could not find the table 'public.leeds' in the schema cache",
                },
            ),
            "HTTP 404: PGRST205: Could not find the table 'public.leeds' in the schema cache: "
            "Perhaps you meant the table 'public.leads'",
        ),
        (
            lambda client: client.insert(TABLE, [ANA]),
            f"POST {TABLE_URL}",
            httpx.Response(
                409,
                json={
                    "code": "23505",
                    "details": "Key (email)=(ana@example.com) already exists.",
                    "hint": None,
                    "message": 'duplicate key value violates unique constraint "leads_email_key"',
                },
            ),
            'HTTP 409: 23505: duplicate key value violates unique constraint "leads_email_key": '
            "Key (email)=(ana@example.com) already exists.",
        ),
        (
            lambda client: client.upload("druks-smoke", OBJECT, b"", "text/csv", upsert=False),
            f"POST {OBJECT_URL}",
            httpx.Response(
                400,
                json={
                    "statusCode": "409",
                    "code": "ResourceAlreadyExists",
                    "error": "Duplicate",
                    "message": "The resource already exists",
                },
            ),
            "HTTP 400: ResourceAlreadyExists: The resource already exists",
        ),
        (
            lambda client: client.download("druks-smoke", OBJECT),
            f"GET {OBJECT_URL}",
            httpx.Response(502, text="<html>Bad gateway</html>"),
            "HTTP 502: Bad Gateway",
        ),
    ],
    ids=["unknown table", "duplicate row", "object at the path", "answer with no json"],
)
async def test_a_refused_call_raises_the_error_of_supabase(
    supabase, client, supabase_api, call, request_line, answer, reason
):
    supabase_api.answers = [answer]

    with pytest.raises(supabase.SupabaseError) as raised:
        await call(client)

    assert str(raised.value) == f"Supabase answered {request_line} with {reason}"
