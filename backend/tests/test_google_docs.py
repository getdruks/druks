import json
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from druks.services import Connection
from druks.services.google import GoogleError

ACCESS_TOKEN = "ya29.a0-docs-token"
EDIT = {
    "requests": [{"insertText": {"location": {"index": 1}, "text": "Ship the docs."}}],
    "writeControl": {"requiredRevisionId": "rev-1"},
}


@pytest.fixture
def google_docs(declared_services):
    # No app of the suite uses the service, so only these tests declare it.
    return import_module("druks.services.google_docs")


def _sign_in(monkeypatch, google_docs, answer):
    requests: list[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return answer(request)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle))
    )
    monkeypatch.setattr(Connection, "get_access_token", AsyncMock(return_value=ACCESS_TOKEN))
    return Connection(google_docs.GoogleDocs, SimpleNamespace(id="sign-in-1")), requests


async def test_the_client_sends_google_its_json_with_the_token_of_the_sign_in(
    monkeypatch, google_docs
):
    answers = {
        ("POST", "/v1/documents"): {"documentId": "doc-1"},
        ("GET", "/v1/documents/doc-1"): {"documentId": "doc-1", "revisionId": "rev-1"},
        ("POST", "/v1/documents/doc-1:batchUpdate"): {"documentId": "doc-1", "replies": [{}]},
    }
    sign_in, requests = _sign_in(
        monkeypatch,
        google_docs,
        lambda request: httpx.Response(200, json=answers[request.method, request.url.path]),
    )

    docs = await google_docs.GoogleDocs.get_client(sign_in)
    answered = [
        await docs.create_document("Standup"),
        await docs.get_document("doc-1"),
        await docs.batch_update("doc-1", EDIT),
    ]

    assert answered == list(answers.values())
    assert [(request.method, str(request.url)) for request in requests] == [
        ("POST", "https://docs.googleapis.com/v1/documents"),
        ("GET", "https://docs.googleapis.com/v1/documents/doc-1"),
        ("POST", "https://docs.googleapis.com/v1/documents/doc-1:batchUpdate"),
    ]
    assert [request.headers["Authorization"] for request in requests] == [
        f"Bearer {ACCESS_TOKEN}"
    ] * 3
    created, read, updated = requests
    assert json.loads(created.content) == {"title": "Standup"}
    assert read.content == b""
    assert json.loads(updated.content) == EDIT


@pytest.mark.parametrize(
    ("status_code", "answer", "message"),
    [
        (
            400,
            {
                "json": {
                    "error": {
                        "code": 400,
                        "message": "Index 9 must be less than the end index of the referenced "
                        "segment, 2.",
                        "status": "INVALID_ARGUMENT",
                    }
                }
            },
            "Index 9 must be less than the end index of the referenced segment, 2.",
        ),
        (502, {"text": "<html>Error</html>"}, "Bad Gateway"),
    ],
    ids=["message of google", "page with no json"],
)
async def test_a_refused_request_raises_the_status_and_the_message_of_google(
    monkeypatch, google_docs, status_code, answer, message
):
    sign_in, _ = _sign_in(
        monkeypatch, google_docs, lambda request: httpx.Response(status_code, **answer)
    )
    docs = await google_docs.GoogleDocs.get_client(sign_in)

    with pytest.raises(GoogleError) as raised:
        await docs.batch_update("doc-1", EDIT)

    assert str(raised.value) == (
        "Google answered POST https://docs.googleapis.com/v1/documents/doc-1:batchUpdate "
        f"with HTTP {status_code}: {message}"
    )
    assert raised.value.status_code == status_code
