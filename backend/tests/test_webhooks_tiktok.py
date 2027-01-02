import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import install_service
from druks.registry import service_registry
from druks.testing import make_settings
from fastapi import HTTPException

API = "https://business-api.tiktok.com/open_api/v1.3"
SECRET = "tiktok-app-secret"
TOKEN = "act.tiktok-access-token"
ACCOUNT = "_000abPL1cJIdVefgDhGijkl2mFn3AB0abY4"
PERSON = "+ABc1D2/E0fGhijklMNOrD34vDW/zDiZUNRH5Jyahue6OcA7b8ZpwnqXV9u1Uh+k"
OWNER = "+BCd2E3/F1gHijklMNOpqE45wEX/aEjAVOSJ6Kzbivf7PdB8c9AqxorYW0v2Vi+l"
COMMENT = "7247303576418566913"
PARENT = "7235861947622916866"
POST = "7203946942097902849"
# 2026-12-18T09:05:02.431Z, in milliseconds.
WRITTEN = 1797584702431


def commented(action: str = "insert", **fields) -> dict:
    return {
        "comment_id": int(COMMENT),
        "video_id": int(POST),
        "comment_type": "comment",
        "comment_action": action,
        "unique_identifier": PERSON,
        "timestamp": WRITTEN,
        "text": "Where can I buy it?",
        **fields,
    }


def commented_with_high_intent(sender: str = PERSON) -> dict:
    return {
        "from": "ana.lima",
        "to": "acme",
        "timestamp": WRITTEN,
        "unique_identifier": PERSON,
        "from_user": {"id": sender, "role": "personal_account"},
        "to_user": {"id": ACCOUNT, "role": "business_account"},
        "comment_id": COMMENT,
        "comment_text": "How much is it?",
        "is_follower": True,
    }


def listed(*comments: dict) -> httpx.Response:
    data = {"comments": list(comments), "cursor": 0, "has_more": False}
    return httpx.Response(200, json={"code": 0, "message": "OK", "request_id": "r", "data": data})


def comment(comment_id: str = COMMENT, owner: bool = False, **fields) -> dict:
    return {
        "comment_id": comment_id,
        "video_id": POST,
        "unique_identifier": OWNER if owner else PERSON,
        "create_time": "1797584702",
        "text": "Where can I buy it?",
        "owner": owner,
        **fields,
    }


def sign(body: bytes, signed_at: int, secret: str = SECRET) -> str:
    signature = hmac.new(secret.encode(), f"{signed_at}.".encode() + body, hashlib.sha256)
    return f"t={signed_at},s={signature.hexdigest()}"


def delivery(tmp_path, event: str, content: dict, *, signature=sign, account=ACCOUNT):
    body = json.dumps(
        {
            "client_key": "7043848340043202562",
            "event": event,
            "create_time": int(time.time()),
            "user_openid": account,
            "content": json.dumps(content),
        }
    ).encode()
    headers = {}
    if signature:
        headers["tiktok-signature"] = signature(body, int(time.time()))
    request = SimpleNamespace(headers=headers, body=AsyncMock(return_value=body))
    return import_module("druks.services.tiktok.webhooks").TiktokEvents(
        request=request, kwargs={}, settings=make_settings(tmp_path)
    )


@pytest.fixture(autouse=True)
async def tiktok(declared_services, druks_db):
    # No app of the suite uses TikTok, so only these tests declare it.
    service = import_module("druks.services.tiktok").Tiktok
    service_registry.register(service)
    await install_service(
        "tiktok",
        access_token=TOKEN,
        identity={"business_id": ACCOUNT, "client_id": "7043848340043202562"},
        secrets={"client_secret": SECRET},
    )
    return service


@pytest.fixture
def published(monkeypatch):
    events = []

    async def publish(_session, name, **facts):
        events.append((name, facts))

    monkeypatch.setattr("druks.signals.publish", publish)
    return events


@pytest.mark.parametrize(
    "signature",
    [
        None,
        lambda body, signed_at: sign(body, signed_at, secret="another-secret"),
        lambda body, signed_at: sign(body + b" ", signed_at),
        lambda body, signed_at: sign(body, signed_at - 301),
    ],
    ids=["missing", "another secret", "another body", "signed 301 seconds ago"],
)
async def test_a_delivery_without_a_valid_signature_of_tiktok_is_refused(
    tmp_path, druks_db, tiktok_api, published, signature
):
    with pytest.raises(HTTPException) as refused:
        await delivery(tmp_path, "comment.update", commented(), signature=signature).respond(
            druks_db
        )

    assert refused.value.status_code == 401
    assert (tiktok_api.requests, published) == ([], [])


async def test_a_new_comment_publishes_its_fields(tmp_path, druks_db, tiktok_api, published):
    tiktok_api.answers = [listed(comment())]

    response = await delivery(tmp_path, "comment.update", commented()).respond(druks_db)

    assert (response.status_code, json.loads(response.body)) == (200, {"accepted": True})
    [read] = tiktok_api.requests
    assert (read.url, read.headers["Access-Token"]) == (
        httpx.URL(
            f"{API}/business/comment/list/",
            params={"business_id": ACCOUNT, "video_id": POST, "comment_ids": f'["{COMMENT}"]'},
        ),
        TOKEN,
    )
    assert published == [
        (
            "tiktok.comment_received",
            {
                "conversation_key": f"tiktok:{ACCOUNT}:{PERSON}",
                "message_id": COMMENT,
                "network": "tiktok",
                "account": ACCOUNT,
                "person": PERSON,
                "direction": "in",
                "author_is_bot": False,
                "kind": "comment",
                "text": "Where can I buy it?",
                "sent_at": datetime(2026, 12, 18, 9, 5, 2, 431000, tzinfo=UTC),
                "live_post": f"tiktok:{POST}",
                "post_id": POST,
                "comment_id": COMMENT,
            },
        )
    ]


@pytest.mark.parametrize("author_is_bot", [False, True], ids=["by hand", "by Druks"])
async def test_a_reply_of_the_account_publishes_in_the_conversation_of_the_other_person(
    tmp_path, druks_db, tiktok, tiktok_api, published, author_is_bot
):
    if author_is_bot:
        client = await tiktok.get_client()
        tiktok_api.answers = [
            httpx.Response(200, json={"code": 0, "data": {"comment_id": COMMENT}})
        ]
        await client.reply_to_comment(ACCOUNT, POST, PARENT, "In our shop.")
        tiktok_api.requests.clear()

    reply = commented(
        comment_type="reply",
        parent_comment_id=int(PARENT),
        unique_identifier=OWNER,
        text="In our shop.",
    )
    tiktok_api.answers = [
        listed(comment(owner=True, parent_comment_id=PARENT, text="In our shop.")),
        listed(comment(comment_id=PARENT)),
    ]

    await delivery(tmp_path, "comment.update", reply).respond(druks_db)

    assert [request.url.params["comment_ids"] for request in tiktok_api.requests] == [
        f'["{COMMENT}"]',
        f'["{PARENT}"]',
    ]
    assert published == [
        (
            "tiktok.comment_received",
            {
                "conversation_key": f"tiktok:{ACCOUNT}:{PERSON}",
                "message_id": COMMENT,
                "network": "tiktok",
                "account": ACCOUNT,
                "person": PERSON,
                "direction": "out",
                "author_is_bot": author_is_bot,
                "kind": "comment",
                "text": "In our shop.",
                "sent_at": datetime(2026, 12, 18, 9, 5, 2, 431000, tzinfo=UTC),
                "live_post": f"tiktok:{POST}",
                "post_id": POST,
                "comment_id": COMMENT,
            },
        )
    ]


async def test_a_high_intent_comment_publishes_its_fields_with_no_post(
    tmp_path, druks_db, tiktok_api, published
):
    await delivery(
        tmp_path, "im_receive_high_intent_comment", commented_with_high_intent()
    ).respond(druks_db)

    assert published == [
        (
            "tiktok.high_intent_comment_received",
            {
                "conversation_key": f"tiktok:{ACCOUNT}:{PERSON}",
                "message_id": COMMENT,
                "network": "tiktok",
                "account": ACCOUNT,
                "person": PERSON,
                "direction": "in",
                "kind": "comment",
                "text": "How much is it?",
                "sent_at": datetime(2026, 12, 18, 9, 5, 2, 431000, tzinfo=UTC),
                "comment_id": COMMENT,
            },
        )
    ]
    # The event of TikTok names no post, and Druks reads none.
    assert tiktok_api.requests == []


@pytest.mark.parametrize(
    ("event", "content", "answers"),
    [
        ("comment.update", commented(unique_identifier=OWNER), [listed(comment(owner=True))]),
        (
            "comment.update",
            commented(comment_type="reply", parent_comment_id=int(PARENT), unique_identifier=OWNER),
            [
                listed(comment(owner=True, parent_comment_id=PARENT)),
                listed(comment(owner=True, comment_id=PARENT)),
            ],
        ),
        ("im_receive_high_intent_comment", commented_with_high_intent(sender=ACCOUNT), []),
    ],
    ids=["no reply", "reply to the account itself", "high-intent comment"],
)
async def test_a_comment_of_the_account_that_answers_no_other_person_publishes_nothing(
    tmp_path, druks_db, tiktok_api, published, event, content, answers
):
    tiktok_api.answers = answers

    response = await delivery(tmp_path, event, content).respond(druks_db)

    assert response.status_code == 200
    assert (tiktok_api.answers, published) == ([], [])


@pytest.mark.parametrize(
    ("event", "content"),
    [
        ("comment.update", commented()),
        ("im_receive_high_intent_comment", commented_with_high_intent()),
    ],
    ids=["comment", "high-intent comment"],
)
async def test_an_event_of_another_account_publishes_nothing(
    tmp_path, druks_db, tiktok_api, published, event, content
):
    response = await delivery(tmp_path, event, content, account="_000another").respond(druks_db)

    assert response.status_code == 200
    assert (tiktok_api.requests, published) == ([], [])


@pytest.mark.parametrize("action", ["delete", "set_to_hidden", "set_to_public"])
async def test_a_change_of_a_comment_after_its_creation_publishes_nothing(
    tmp_path, druks_db, tiktok_api, published, action
):
    response = await delivery(tmp_path, "comment.update", commented(action)).respond(druks_db)

    assert response.status_code == 200
    assert (tiktok_api.requests, published) == ([], [])


async def test_each_event_about_a_comment_publishes_once(tmp_path, druks_db, tiktok_api, published):
    tiktok_api.answers = [listed(comment())]

    for event, content in [
        ("comment.update", commented()),
        ("comment.update", commented()),
        ("im_receive_high_intent_comment", commented_with_high_intent()),
        ("im_receive_high_intent_comment", commented_with_high_intent()),
    ]:
        await delivery(tmp_path, event, content).respond(druks_db)

    assert len(tiktok_api.requests) == 1
    assert [name for name, _ in published] == [
        "tiktok.comment_received",
        "tiktok.high_intent_comment_received",
    ]
