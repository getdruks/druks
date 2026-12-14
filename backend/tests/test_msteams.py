import json
import time
from unittest.mock import AsyncMock

import druks.chat.channels.msteams.subscribers  # noqa: F401 — the webhook publishes to it
import httpx
import httpx2
import jwt as pyjwt
import pytest
from conftest import MANAGER_KEY, bind_ambient_session, connect_service, set_endpoint
from druks.accounts.models import Account
from druks.chat import service
from druks.chat.channels.msteams.channel import MsteamsChannel
from druks.chat.channels.msteams.constants import LINK_KEY
from druks.chat.enums import ConversationSource, MessageRole
from druks.chat.models import Conversation
from druks.redis import get_client
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.microsoft_teams import MicrosoftTeams
from druks.services.microsoft_teams.webhooks import KEYS_KEY

TENANT = "0f3c5b2a-1111-4222-8333-444455556666"
CLIENT = "6731de76-14a6-49ae-97bc-6eba6914391e"
SERVICE_URL = "https://smba.trafficmanager.net/emea/"
ANA = "29:1ana"
ANA_OBJECT_ID = "8a1f3c7e-2222-4333-8444-555566667777"
CHAT = "a:1chat-with-ana"
WEBHOOK = "/_external/msteams/messages/"


@pytest.fixture
async def card(druks_db, manager_keys):
    bind_ambient_session(druks_db)
    row = await connect_service(
        "microsoft_teams",
        identity={"tenant_id": TENANT, "client_id": CLIENT},
        secrets={"client_secret": "secret-1"},
    )
    await druks_db.commit()
    await get_client().set(KEYS_KEY, json.dumps({"manager-1": ["msteams", "outlook"]}))
    return row


@pytest.fixture
def teams(monkeypatch):
    """Answer the bot's calls to Teams locally, and record each request. Teams gives the
    one chat of the bot with Ana, and numbers the messages that the bot posts."""
    requests = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if request.url.path.endswith("/v3/conversations"):
            return httpx2.Response(200, json={"id": CHAT})
        return httpx2.Response(200, json={"id": f"{len(requests)}000"})

    async def handle_async_request(self, request):
        return await httpx2.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    monkeypatch.setattr(MicrosoftTeams, "get_bot_token", AsyncMock(return_value="at-bot"))
    return requests


@pytest.fixture
def delivery(monkeypatch):
    started = AsyncMock()
    monkeypatch.setattr("druks.chat.channels.msteams.channel.DBOS.start_workflow_async", started)
    return started


def sign(**claims) -> dict:
    """The header of a request that Microsoft signed for the bot of the card."""
    token = pyjwt.encode(
        {
            "iss": "https://api.botframework.com",
            "aud": CLIENT,
            "serviceurl": SERVICE_URL,
            "exp": int(time.time()) + 300,
            **claims,
        },
        MANAGER_KEY,
        algorithm="RS256",
        headers={"kid": "manager-1"},
    )
    return {"Authorization": f"Bearer {token}"}


def message_activity(**activity) -> dict:
    return {
        "type": "message",
        "id": "1700000000001",
        "channelId": "msteams",
        "serviceUrl": SERVICE_URL,
        "from": {"id": ANA, "name": "Ana Lima", "aadObjectId": ANA_OBJECT_ID},
        "conversation": {"id": CHAT, "conversationType": "personal"},
        "recipient": {"id": f"28:{CLIENT}", "name": "Druks"},
        "channelData": {"tenant": {"id": TENANT}},
        "text": "Read my runs",
        **activity,
    }


async def link_person(session, account, object_id=ANA_OBJECT_ID):
    await VaultSecret.connect(
        session,
        Audience.service("microsoft_teams"),
        account_id=account.id,
        refresh_token="rt-1",
        scopes=["User.Read"],
        identity={
            "authority": f"https://login.microsoftonline.com/{TENANT}/v2.0",
            "subject": object_id,
            "name": "Ana Lima",
        },
    )
    await session.commit()


def read_posts(teams) -> list[tuple[str, str]]:
    """The address and the text of each message that the bot posted."""
    return [
        (request.url.path, json.loads(request.content)["text"])
        for request in teams
        if request.url.path.endswith("/activities")
    ]


async def test_a_linked_persons_message_reaches_their_own_conversation(
    card, druks_db, druks_client, teams, delivery
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)

    response = await druks_client.post(WEBHOOK, json=message_activity(), headers=sign())

    assert response.status_code == 200
    [conversation] = await Conversation.list_for_account(druks_db, ana)
    assert (
        conversation.source,
        conversation.connection_id,
        conversation.user_id,
        conversation.user_name,
        conversation.thread_id,
    ) == (ConversationSource.MSTEAMS, card.id, ANA, "Ana Lima", "")
    await druks_db.refresh(conversation, ["messages"])
    assert [(message.body, message.source_id) for message in conversation.messages] == [
        ("Read my runs", f"{CHAT}:1700000000001")
    ]
    delivery.assert_awaited_once()
    assert not teams
    await druks_db.refresh(card)
    assert card.identity["service_url"] == SERVICE_URL


@pytest.mark.parametrize(
    "activity",
    [
        {"channelData": {"tenant": {"id": "another-tenant"}}},
        {"channelId": "webchat"},
        {"conversation": {"id": "19:room@thread.tacv2", "conversationType": "channel"}},
        {"conversation": {"id": "19:group@thread.v2", "conversationType": "groupChat"}},
        {"type": "messageReaction"},
        {"text": ""},
    ],
)
async def test_the_webhook_drops_what_is_not_a_personal_chat_message_with_text(
    card, druks_db, druks_client, teams, delivery, activity
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)

    response = await druks_client.post(WEBHOOK, json=message_activity(**activity), headers=sign())

    assert response.status_code == 200
    assert not await Conversation.list_for_account(druks_db, ana)
    assert not teams
    delivery.assert_not_awaited()
    await druks_db.refresh(card)
    assert "service_url" not in card.identity


@pytest.mark.parametrize(
    ("headers", "endorsements"),
    [
        ({}, ["msteams"]),
        (sign(serviceurl="https://attacker.example/"), ["msteams"]),
        (sign(), ["webchat", "directline"]),
    ],
)
async def test_the_webhook_refuses_a_request_that_microsoft_did_not_sign_for_teams(
    card, druks_db, druks_client, delivery, headers, endorsements
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)
    await get_client().set(KEYS_KEY, json.dumps({"manager-1": endorsements}))

    response = await druks_client.post(WEBHOOK, json=message_activity(), headers=headers)

    assert response.status_code == 401
    assert not await Conversation.list_for_account(druks_db, ana)
    delivery.assert_not_awaited()


async def test_the_webhook_names_the_azure_bot_when_the_token_is_for_another_app(
    card, druks_client
):
    response = await druks_client.post(
        WEBHOOK, json=message_activity(), headers=sign(aud="another-app")
    )

    assert response.status_code == 401
    assert response.json()["detail"] == (
        "Microsoft did not sign this request for the app registration of the Microsoft "
        "Teams card. Make sure that the Azure Bot uses the client ID of the card."
    )


async def test_the_webhook_refuses_every_request_until_the_card_is_connected(
    druks_db, druks_client, manager_keys
):
    response = await druks_client.post(WEBHOOK, json=message_activity(), headers=sign())

    assert response.status_code == 401


async def test_the_webhook_reads_microsofts_keys_again_for_a_key_that_it_does_not_know(
    card, druks_db, druks_client, microsoft, teams, delivery
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)
    await get_client().set(KEYS_KEY, json.dumps({"retired-1": ["msteams"]}))
    keys = {"keys": [{"kid": "manager-1", "endorsements": ["msteams"]}, {"kid": "speech-1"}]}
    microsoft.answers = [httpx.Response(200, json=keys)]

    first = await druks_client.post(WEBHOOK, json=message_activity(), headers=sign())
    second = await druks_client.post(
        WEBHOOK, json=message_activity(id="1700000000002"), headers=sign()
    )

    assert (first.status_code, second.status_code) == (200, 200)
    [request] = microsoft.requests
    assert request.url == "https://login.botframework.com/v1/.well-known/keys"
    assert delivery.await_count == 2


async def test_a_message_that_teams_sends_twice_reaches_the_agent_once(
    card, druks_db, druks_client, teams, delivery
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)

    await druks_client.post(WEBHOOK, json=message_activity(), headers=sign())
    await druks_client.post(WEBHOOK, json=message_activity(), headers=sign())

    delivery.assert_awaited_once()


async def test_an_unlinked_person_gets_a_link_that_answers_their_message_once_they_connect(
    card, druks_db, druks_client, teams, delivery
):
    set_endpoint("https://druks.example")

    await druks_client.post(WEBHOOK, json=message_activity(), headers=sign())

    [(welcome_path, welcome), (link_path, sent)] = read_posts(teams)
    assert welcome_path == link_path == f"/emea/v3/conversations/{CHAT}/activities"
    assert welcome.startswith("Hello, I am Druks")
    link = sent.partition("https://druks.example")[2]
    assert not await Conversation.list_for_connection(druks_db, card.id)

    not_linked = await druks_client.get(link, follow_redirects=False)
    assert not_linked.status_code == 307
    assert not_linked.headers["location"].startswith("/api/oauth/microsoft_teams/connect?next=")

    operator = await Account.get_or_create(druks_db, "op@example.com")
    await link_person(druks_db, operator)
    linked = await druks_client.get(link, follow_redirects=False)
    [conversation] = await Conversation.list_for_account(druks_db, operator)
    assert linked.headers["location"] == f"/chat/{conversation.id}"
    await druks_db.refresh(conversation, ["messages"])
    assert [message.source_id for message in conversation.messages] == [f"{CHAT}:1700000000001"]
    delivery.assert_awaited_once()
    expired = await druks_client.get(link, follow_redirects=False)
    assert expired.status_code == 410
    assert "This link expired. Write to the bot again." in expired.text


async def test_a_person_gets_the_welcome_once_and_a_link_for_each_message(
    card, druks_db, druks_client, teams
):
    set_endpoint("https://druks.example")

    await druks_client.post(WEBHOOK, json=message_activity(), headers=sign())
    await druks_client.post(WEBHOOK, json=message_activity(id="1700000000002"), headers=sign())

    texts = [text for _, text in read_posts(teams)]
    assert [text.startswith("Hello, I am Druks") for text in texts] == [True, False, False]


async def test_a_forwarded_link_links_only_the_person_who_opens_it(
    card, druks_db, druks_client, teams, delivery
):
    set_endpoint("https://druks.example")
    await druks_client.post(WEBHOOK, json=message_activity(), headers=sign())
    link = read_posts(teams)[1][1].partition("https://druks.example")[2]
    operator = await Account.get_or_create(druks_db, "op@example.com")
    await link_person(druks_db, operator, object_id="another-object-id")

    response = await druks_client.get(f"{link}?has_connected=true", follow_redirects=False)

    assert response.headers["location"] == "/chat"
    assert not await Conversation.list_for_connection(druks_db, card.id)
    delivery.assert_not_awaited()
    assert await get_client().get(LINK_KEY.format(token=link.rpartition("/")[2]))


async def create_conversation(session, card, account) -> Conversation:
    conversation = await Conversation.get_or_create_for_user(
        session,
        card,
        account_id=account.id,
        source=ConversationSource.MSTEAMS,
        user_id=ANA,
        user_name="Ana Lima",
        user_phone="",
        thread_id="",
    )
    await session.commit()
    return conversation


async def test_a_reply_posts_extended_markdown_in_pieces_and_records_its_teams_id(
    card, druks_db, teams
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    conversation = await create_conversation(druks_db, card, ana)
    reply = await conversation.create_message(druks_db, "a" * 20_001, role=MessageRole.ASSISTANT)

    await MsteamsChannel.send_reply(druks_db, conversation, reply)

    assert json.loads(teams[0].content) == {"members": [{"id": ANA}], "tenantId": TENANT}
    posts = [json.loads(request.content) for request in teams if "/activities" in request.url.path]
    assert [(post["type"], post["textFormat"], len(post["text"])) for post in posts] == [
        ("message", "extendedmarkdown", 20_000),
        ("message", "extendedmarkdown", 1),
    ]
    assert {request.headers["Authorization"] for request in teams} == {"Bearer at-bot"}
    assert {request.url.host for request in teams} == {"smba.trafficmanager.net"}
    assert reply.source_id == f"{CHAT}:2000"


async def test_delivery_reacts_with_eyes_to_the_persons_message(card, druks_db, teams):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    conversation = await create_conversation(druks_db, card, ana)
    await conversation.create_message(druks_db, "Hi", source_id=f"{CHAT}:1700000000001")

    await service.acknowledge_pending(druks_db, conversation)

    [request] = teams
    assert (request.method, request.url.path) == (
        "PUT",
        f"/teams/v3/conversations/{CHAT}/activities/1700000000001/reactions/1f440_eyes",
    )
