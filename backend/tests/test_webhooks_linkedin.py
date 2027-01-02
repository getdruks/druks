import hashlib
import hmac
import json
from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import install_service
from druks.database import session_scope
from druks.registry import service_registry
from druks.testing import make_settings
from fastapi import HTTPException

CLIENT_SECRET = "WPL_AP1.k3yS3cr3t"
TOKEN = "AQX-linkedin-access-token"
PAGE = "urn:li:organization:2414183"
MEMBER = "urn:li:person:f49f2kf0"
ACTIVITY = "urn:li:activity:7012345678901234567"
SHARE = "urn:li:share:7012345678901234560"
# 2026-12-18T09:05:02.431Z, in milliseconds.
CREATED = 1797584702431


def notification(notification_id: int, action: str = "COMMENT", **fields) -> dict:
    return {
        "notificationId": notification_id,
        "organizationalEntity": PAGE,
        "action": action,
        "sourcePost": ACTIVITY,
        "lastModifiedAt": CREATED,
        "subscriber": "urn:li:person:A839rocZ",
        **fields,
    }


def commented(notification_id: int, comment_id: str, **fields) -> dict:
    comment_urn = f"urn:li:comment:({ACTIVITY},{comment_id})"
    return notification(notification_id, generatedActivity=comment_urn, **fields)


def comment(comment_id: str, text: str, actor: str = MEMBER, **fields) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "actor": actor,
            "commentUrn": f"urn:li:comment:({ACTIVITY},{comment_id})",
            "created": {"actor": actor, "time": CREATED},
            "id": comment_id,
            "lastModified": {"actor": actor, "time": CREATED},
            "message": {"attributes": [], "text": text},
            "object": ACTIVITY,
            **fields,
        },
    )


def receive(tmp_path, request: SimpleNamespace):
    return import_module("druks.services.linkedin.webhooks").LinkedinEvents(
        request=request, kwargs={}, settings=make_settings(tmp_path)
    )


def sign(body: bytes, secret: str = CLIENT_SECRET) -> str:
    return hmac.new(secret.encode(), b"hmacsha256=" + body, hashlib.sha256).hexdigest()


def delivery(tmp_path, *notifications: dict, signature=sign):
    body = json.dumps(
        {"type": "ORGANIZATION_SOCIAL_ACTION_NOTIFICATIONS", "notifications": list(notifications)}
    ).encode()
    headers = {"x-li-signature": signature(body)} if signature else {}
    return receive(tmp_path, SimpleNamespace(headers=headers, body=AsyncMock(return_value=body)))


@pytest.fixture(autouse=True)
async def linkedin(declared_services, druks_db):
    # No app of the suite uses LinkedIn, so only these tests declare it.
    service_registry.register(import_module("druks.services.linkedin").Linkedin)
    await install_service(
        "linkedin",
        access_token=TOKEN,
        identity={"application_id": "212345678", "organization_id": "2414183", "client_id": "78x"},
        secrets={"client_secret": CLIENT_SECRET},
    )


@pytest.fixture
def comments(monkeypatch):
    fake = SimpleNamespace(read=[], answers={})

    def handle(request: httpx.Request) -> httpx.Response:
        comment_id = request.url.path.rpartition("/")[2]
        fake.read.append(comment_id)
        return fake.answers[comment_id]

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return fake


@pytest.fixture
def published(monkeypatch):
    events = []

    async def publish(_session, name, **facts):
        events.append((name, facts))

    monkeypatch.setattr("druks.signals.publish", publish)
    return events


async def test_the_check_of_the_address_gets_the_challenge_signed_with_the_client_secret(
    tmp_path,
):
    challenge = "890e4665-4dfe-4ab1-b689-ed553bceeed0"
    request = SimpleNamespace(query_params={"challengeCode": challenge})

    response = await receive(tmp_path, request).respond_to_check()

    assert (response.status_code, response.headers["content-type"]) == (200, "application/json")
    assert json.loads(response.body) == {
        "challengeCode": challenge,
        "challengeResponse": "042698bd219ccfce16e3d3ee23f139213def5961c6ad4fa23719d08303ab787e",
    }


async def test_the_check_refuses_a_challenge_that_is_not_a_uuid(tmp_path):
    body = json.dumps({"type": "ORGANIZATION_SOCIAL_ACTION_NOTIFICATIONS", "notifications": []})
    request = SimpleNamespace(query_params={"challengeCode": f"hmacsha256={body}"})

    with pytest.raises(HTTPException) as refused:
        await receive(tmp_path, request).respond_to_check()

    assert refused.value.status_code == 400


@pytest.mark.parametrize(
    "signature",
    [
        None,
        lambda body: hmac.new(CLIENT_SECRET.encode(), body, hashlib.sha256).hexdigest(),
        lambda body: f"hmacsha256={sign(body)}",
        lambda body: sign(body, secret="WPL_AP1.another-secret"),
    ],
    ids=["missing", "body alone", "marker in the header", "another secret"],
)
async def test_a_delivery_without_the_signature_of_linkedin_is_refused_before_any_read(
    tmp_path, druks_db, comments, published, signature
):
    comments.answers = {"7001": comment("7001", "Where can I buy it?")}

    with pytest.raises(HTTPException) as refused:
        await delivery(tmp_path, commented(1, "7001"), signature=signature).respond(druks_db)

    assert refused.value.status_code == 401
    assert (comments.read, published) == ([], [])


async def test_a_delivery_skips_comments_of_the_page_that_answer_no_other_person(
    tmp_path, druks_db, comments, published
):
    comments.answers = {
        "7001": comment("7001", "Where can I buy it?"),
        "7004": comment("7004", "Thank you all!", actor=PAGE),
        "7005": comment(
            "7005", "See our shop.", actor=PAGE, parentComment=f"urn:li:comment:({ACTIVITY},7004)"
        ),
        "7006": comment("7006", "Does it ship to Lisbon?", actor="urn:li:person:pwo82E2v"),
        "7008": comment("7008", "We have a shop in Lisbon."),
    }
    events = delivery(
        tmp_path,
        commented(1, "7001"),
        notification(2, "LIKE"),
        commented(3, "7003", organizationalEntity="urn:li:organization:5515715"),
        commented(4, "7004"),
        commented(5, "7005", action="ADMIN_COMMENT"),
        commented(6, "7006"),
        commented(7, "7007", action="COMMENT_EDIT"),
        commented(8, "7008", action="ADMIN_COMMENT"),
    )

    response = await events.respond(druks_db)

    assert (response.status_code, json.loads(response.body)) == (200, {"accepted": True})
    assert comments.read == ["7001", "7004", "7005", "7004", "7006", "7008"]
    assert [(name, event["comment_id"]) for name, event in published] == [
        ("linkedin.comment_received", "7001"),
        ("linkedin.comment_received", "7006"),
    ]


async def test_a_comment_publishes_its_fields_and_the_share_when_linkedin_decorates_it(
    tmp_path, druks_db, comments, published
):
    comments.answers = {
        "7001": comment("7001", "Where can I buy it?"),
        "7002": comment("7002", "Is there a blue one?"),
    }
    decorated = commented(
        1,
        "7001",
        decoratedSourcePost={"entity": SHARE, "owner": PAGE, "text": "Our new bike"},
        # The event takes the comment that the API gives, not this decoration.
        decoratedGeneratedActivity={"comment": {"owner": MEMBER, "text": "Where can I"}},
    )

    await delivery(tmp_path, decorated, commented(2, "7002")).respond(druks_db)

    fields = {
        "conversation_key": "linkedin:2414183:f49f2kf0",
        "network": "linkedin",
        "account": "2414183",
        "person": "f49f2kf0",
        "direction": "in",
        "kind": "comment",
        "sent_at": datetime(2026, 12, 18, 9, 5, 2, 431000, tzinfo=UTC),
    }
    assert published == [
        (
            "linkedin.comment_received",
            {
                **fields,
                "message_id": "7001",
                "text": "Where can I buy it?",
                "live_post": f"linkedin:{SHARE}",
                "comment_id": "7001",
            },
        ),
        (
            "linkedin.comment_received",
            {
                **fields,
                "message_id": "7002",
                "text": "Is there a blue one?",
                "live_post": "",
                "comment_id": "7002",
            },
        ),
    ]


@pytest.mark.parametrize("action", ["COMMENT", "ADMIN_COMMENT"])
async def test_a_reply_of_the_page_publishes_in_the_conversation_of_the_other_person(
    tmp_path, druks_db, comments, published, action
):
    comments.answers = {
        "7001": comment(
            "7001", "Where can I buy it?", created={"actor": MEMBER, "time": CREATED - 60000}
        ),
        "7002": comment(
            "7002", "In our shop.", actor=PAGE, parentComment=f"urn:li:comment:({ACTIVITY},7001)"
        ),
    }
    reply = commented(2, "7002", action=action, decoratedSourcePost={"entity": SHARE})

    await delivery(tmp_path, reply).respond(druks_db)

    assert published == [
        (
            "linkedin.comment_received",
            {
                "conversation_key": "linkedin:2414183:f49f2kf0",
                "message_id": "7002",
                "network": "linkedin",
                "account": "2414183",
                "person": "f49f2kf0",
                "direction": "out",
                "kind": "comment",
                "text": "In our shop.",
                "sent_at": datetime(2026, 12, 18, 9, 5, 2, 431000, tzinfo=UTC),
                "live_post": f"linkedin:{SHARE}",
                "comment_id": "7002",
            },
        )
    ]


async def test_a_notification_that_linkedin_sends_again_publishes_nothing(
    tmp_path, druks_db, comments, published
):
    comments.answers = {
        "7001": comment("7001", "Where can I buy it?"),
        "7002": comment("7002", "Is there a blue one?"),
    }

    await delivery(tmp_path, commented(1, "7001")).respond(druks_db)
    await delivery(tmp_path, commented(1, "7001")).respond(druks_db)
    await delivery(tmp_path, commented(2, "7002"), commented(1, "7001")).respond(druks_db)

    assert comments.read == ["7001", "7002"]
    assert [event["comment_id"] for _, event in published] == ["7001", "7002"]


async def test_a_delivery_that_fails_publishes_each_of_its_comments_on_the_retry(
    tmp_path, druks_db, comments, published
):
    LinkedinError = import_module("druks.services.linkedin").LinkedinError
    comments.answers = {
        "7001": comment("7001", "Where can I buy it?"),
        "7002": httpx.Response(500, json={"status": 500, "message": "Internal Server Error"}),
    }
    notifications = (commented(1, "7001"), commented(2, "7002"))

    with pytest.raises(LinkedinError):
        # The session of the request, which rolls back on the error.
        async with session_scope() as session:
            await delivery(tmp_path, *notifications).respond(session)
    comments.answers["7002"] = comment("7002", "Is there a blue one?")
    await delivery(tmp_path, *notifications).respond(druks_db)

    # The failed delivery dropped what its first comment wrote, so the retry publishes it again.
    assert [event["comment_id"] for _, event in published] == ["7001", "7001", "7002"]


async def test_a_comment_that_its_author_deleted_publishes_nothing_and_the_others_publish(
    tmp_path, druks_db, comments, published
):
    comments.answers = {
        "7001": httpx.Response(404, json={"status": 404, "message": "Comment not found"}),
        "7002": comment("7002", "Is there a blue one?"),
    }

    response = await delivery(tmp_path, commented(1, "7001"), commented(2, "7002")).respond(
        druks_db
    )

    assert (response.status_code, json.loads(response.body)) == (200, {"accepted": True})
    assert [event["comment_id"] for _, event in published] == ["7002"]


async def test_a_comment_urn_with_a_space_after_the_comma_reads_the_comment(
    tmp_path, druks_db, comments, published
):
    comments.answers = {"7001": comment("7001", "Where can I buy it?")}
    # The decorated comment of LinkedIn's sample notification writes the URN this way.
    urn = f"urn:li:comment:({ACTIVITY}, 7001)"

    await delivery(tmp_path, notification(1, generatedActivity=urn)).respond(druks_db)

    assert comments.read == ["7001"]
    assert [event["comment_id"] for _, event in published] == ["7001"]


async def test_a_comment_urn_of_another_shape_fails_the_delivery_before_any_read(
    tmp_path, druks_db, comments, published
):
    LinkedinError = import_module("druks.services.linkedin").LinkedinError
    # LinkedIn's sample notification names the thread without urn:li:.
    urn = "urn:li:comment:(activity:63434434348, 12345)"

    with pytest.raises(LinkedinError):
        await delivery(tmp_path, notification(1, generatedActivity=urn)).respond(druks_db)

    assert (comments.read, published) == ([], [])
