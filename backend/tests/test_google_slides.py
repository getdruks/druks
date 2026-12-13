import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import Connection

PRESENTATIONS = "https://slides.googleapis.com/v1/presentations"
DECK = {"presentationId": "deck-1", "title": "Weekly report", "revisionId": "rev-1"}
EDIT = {
    "requests": [
        {
            "createSlide": {
                "objectId": "report_slide",
                "slideLayoutReference": {"predefinedLayout": "TITLE_ONLY"},
            }
        },
        {
            "replaceAllText": {
                "containsText": {"text": "{{team}}", "matchCase": True},
                "replaceText": "Platform",
            }
        },
    ],
    "writeControl": {"requiredRevisionId": "rev-1"},
}


@pytest.fixture
def google_slides(declared_services):
    # No app of the suite uses the service, so only these tests declare it.
    return import_module("druks.services.google_slides").GoogleSlides


async def test_each_call_sends_google_its_json_with_the_token_of_the_sign_in(
    monkeypatch, google_slides
):
    applied = {
        "presentationId": "deck-1",
        "replies": [
            {"createSlide": {"objectId": "report_slide"}},
            {"replaceAllText": {"occurrencesChanged": 1}},
        ],
        "writeControl": {"requiredRevisionId": "rev-2"},
    }
    answers = [
        httpx.Response(200, json=DECK),
        httpx.Response(200, json=DECK),
        httpx.Response(200, json=applied),
    ]
    requests: list[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return answers.pop(0)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle))
    )
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value="at-google"))
    connection = Connection(google_slides, SimpleNamespace(id="sign-in-1"))
    slides = await google_slides.get_client(connection)

    assert await slides.create_presentation("Weekly report") == DECK
    assert await slides.get_presentation("deck-1") == DECK
    assert await slides.batch_update("deck-1", EDIT) == applied

    assert [(request.method, str(request.url)) for request in requests] == [
        ("POST", PRESENTATIONS),
        ("GET", f"{PRESENTATIONS}/deck-1"),
        ("POST", f"{PRESENTATIONS}/deck-1:batchUpdate"),
    ]
    assert {request.headers["Authorization"] for request in requests} == {"Bearer at-google"}
    created, read, updated = requests
    assert json.loads(created.content) == {"title": "Weekly report"}
    assert read.content == b""
    assert json.loads(updated.content) == EDIT
