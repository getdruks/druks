import inspect
import json
import logging
import time
from unittest.mock import AsyncMock

import druks.chat.channels.msteams.subscribers  # noqa: F401 — the webhook publishes to it
import httpx
import httpx2
import jwt as pyjwt
import pytest
from conftest import MANAGER_KEY, bind_ambient_session, connect_service, set_endpoint
from druks import ui
from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.chat import service
from druks.chat.channels.msteams import delivery as msteams_delivery
from druks.chat.channels.msteams.channel import MsteamsChannel
from druks.chat.channels.msteams.constants import LINK_KEY
from druks.chat.enums import ConversationSource, MessageRole
from druks.chat.exceptions import FormError
from druks.chat.models import Conversation
from druks.durable import Run
from druks.durable.dbos_state import workflow_status
from druks.files import File
from druks.files.storage import get_file_storage
from druks.notifications.buttons import encode_action, encode_button
from druks.notifications.exceptions import DeliveryError
from druks.notifications.models import Notification
from druks.notifications.outbox import close_notifications
from druks.notifications.services import create_park_notification
from druks.redis import get_client
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.microsoft_teams import MicrosoftTeams
from druks.services.microsoft_teams.services import SERVICE_URL_KEY
from druks.services.microsoft_teams.webhooks import FILE_DOWNLOAD_INFO, KEYS_KEY, replace_buttons
from druks.testing import seed_run
from druks_field_notes.workflows import Summarize
from sqlalchemy import update

TENANT = "0f3c5b2a-1111-4222-8333-444455556666"
CLIENT = "6731de76-14a6-49ae-97bc-6eba6914391e"
SERVICE_URL = "https://smba.trafficmanager.net/emea/"
ANA = "29:1ana"
ANA_OBJECT_ID = "8a1f3c7e-2222-4333-8444-555566667777"
CHAT = "a:1chat-with-ana"
BEN = "29:1ben"
BEN_OBJECT_ID = "9b2e4d8f-3333-4444-8555-666677778888"
TEAM = "19:general@thread.tacv2"
GROUP = "5e7a9c1b-4444-4555-8666-777788889999"
THREAD = "19:room@thread.tacv2;messageid=1700000000000"
TAG = "<at>Druks</at>"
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
def refusals():
    return []


@pytest.fixture
def teams(monkeypatch, refusals):
    """Answer the bot's calls to Teams locally, and record each request. Teams gives the
    one chat of the bot with Ana, and numbers the messages that the bot posts."""
    requests = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if request.url.path.endswith("/v3/conversations"):
            return httpx2.Response(200, json={"id": CHAT})
        if "/v3/teams/" in request.url.path:
            return httpx2.Response(200, json={"id": TEAM, "aadGroupId": GROUP})
        if refusals:
            return httpx2.Response(refusals.pop(0), json={"error": {"code": "MessageSizeTooBig"}})
        return httpx2.Response(200, json={"id": f"{len(requests)}000"})

    async def handle_async_request(self, request):
        return await httpx2.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    monkeypatch.setattr(
        MicrosoftTeams, "get_app_token", AsyncMock(side_effect=lambda resource: f"at-{resource}")
    )
    return requests


@pytest.fixture
def delivery(monkeypatch):
    started = AsyncMock()
    monkeypatch.setattr("druks.durable.engine.start_workflow", started)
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


def channel_activity(text: str = "Read my runs", **activity) -> dict:
    """A message in the thread of a team channel. ``text`` follows the bot's tag; ``None``
    leaves the tag out."""
    return message_activity(
        text=f"{TAG} {text}" if text is not None else "thanks",
        conversation={"id": THREAD, "conversationType": "channel"},
        channelData={"tenant": {"id": TENANT}, "team": {"id": TEAM}},
        entities=[
            {"type": "mention", "text": TAG, "mentioned": {"id": f"28:{CLIENT}", "name": "Druks"}}
        ]
        if text is not None
        else [],
        **activity,
    )


def shared_file(name: str = "plan.pdf") -> dict:
    """A file that a person attached to a message in Teams."""
    return {
        "contentType": FILE_DOWNLOAD_INFO,
        "name": name,
        "content": {
            "downloadUrl": f"https://contoso-my.sharepoint.com/download/{name}?tempauth=v1",
            "uniqueId": "1150D938-8870-4044-9F2C-5BBDEBA70C8C",
            "fileType": name.rpartition(".")[2],
        },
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
    assert await get_client().get(SERVICE_URL_KEY) == SERVICE_URL.encode()


@pytest.mark.parametrize(
    "activity",
    [
        {"channelData": {"tenant": {"id": "another-tenant"}}},
        {"channelId": "webchat"},
        {"conversation": {"id": "19:group@thread.v2", "conversationType": "groupChat"}},
        {"from": {"id": f"28:{CLIENT}", "name": "Druks"}},
        {"type": "messageReaction"},
        {"text": ""},
        {"text": "", "attachments": [{"contentType": "text/html", "content": "<p></p>"}]},
    ],
)
async def test_the_webhook_drops_what_is_not_a_persons_message_with_text_or_a_file(
    card, druks_db, druks_client, teams, delivery, activity
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)

    response = await druks_client.post(WEBHOOK, json=message_activity(**activity), headers=sign())

    assert response.status_code == 200
    assert not await Conversation.list_for_account(druks_db, ana)
    assert not teams
    delivery.assert_not_awaited()
    assert not await get_client().get(SERVICE_URL_KEY)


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


async def test_the_webhook_refuses_a_token_that_names_no_address_for_teams(
    card, druks_db, druks_client, delivery
):
    response = await druks_client.post(
        WEBHOOK, json=message_activity(serviceUrl=None), headers=sign(serviceurl=None)
    )

    assert response.status_code == 401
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


@pytest.mark.usefixtures("tmp_data_dir")
async def test_a_file_a_linked_person_sends_is_a_druks_file_on_their_message(
    card, druks_db, druks_client, teams, delivery, microsoft
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)
    microsoft.answers = [
        httpx.Response(200, content=body) for body in (b"%PDF-1", b"%PDF-2", b"x,y")
    ]

    file_only = message_activity(attachments=[shared_file()])
    del file_only["text"]
    await druks_client.post(WEBHOOK, json=file_only, headers=sign())
    await druks_client.post(
        WEBHOOK,
        json=message_activity(
            id="1700000000002",
            text="both of these",
            attachments=[shared_file("a.pdf"), shared_file("b.csv")],
        ),
        headers=sign(),
    )

    [conversation] = await Conversation.list_for_account(druks_db, ana)
    await druks_db.refresh(conversation, ["messages"])
    assert [
        (message.body, message.source_id, message.file.name, message.file.content_type)
        for message in conversation.messages
    ] == [
        ("", f"{CHAT}:1700000000001", "plan.pdf", "application/pdf"),
        ("both of these", f"{CHAT}:1700000000002", "a.pdf", "application/pdf"),
        ("", f"{CHAT}:1700000000002;file=1", "b.csv", "text/csv"),
    ]
    assert get_file_storage().open(conversation.messages[2].file.id) == b"x,y"
    assert [request.url.path for request in microsoft.requests] == [
        "/download/plan.pdf",
        "/download/a.pdf",
        "/download/b.csv",
    ]
    assert delivery.await_count == 2


async def test_a_file_that_teams_does_not_give_saves_nothing_and_the_bot_says_so(
    card, druks_db, druks_client, teams, delivery, microsoft, caplog
):
    caplog.set_level(logging.WARNING)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)
    microsoft.answers = [httpx.Response(401)]

    await druks_client.post(
        WEBHOOK,
        json=message_activity(text="Read this", attachments=[shared_file()]),
        headers=sign(),
    )

    assert not await Conversation.list_for_account(druks_db, ana)
    assert read_posts(teams) == [
        (
            f"/emea/v3/conversations/{CHAT}/activities",
            "I could not download plan.pdf from Teams. Send it again. "
            "If it fails again, ask your Druks admin.",
        )
    ]
    delivery.assert_not_awaited()
    assert "Teams answered the download of plan.pdf with HTTP 401" in caplog.text
    assert "tempauth" not in caplog.text


async def test_the_bot_takes_no_file_from_a_team_channel(
    card, druks_db, druks_client, teams, delivery, microsoft
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)

    await druks_client.post(
        WEBHOOK, json=channel_activity(attachments=[shared_file()]), headers=sign()
    )

    [conversation] = await Conversation.list_for_account(druks_db, ana)
    await druks_db.refresh(conversation, ["messages"])
    assert [(message.body, message.file) for message in conversation.messages] == [
        ("Read my runs", None)
    ]
    assert not microsoft.requests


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


async def create_conversation(session, card, account, *, thread_id="") -> Conversation:
    conversation = await Conversation.get_or_create_for_user(
        session,
        card,
        account_id=account.id,
        source=ConversationSource.MSTEAMS,
        user_id=ANA,
        user_name="Ana Lima",
        user_phone="",
        thread_id=thread_id,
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


async def test_a_reply_sent_again_after_a_refusal_posts_no_piece_twice(
    card, druks_db, teams, monkeypatch
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    conversation = await create_conversation(druks_db, card, ana)
    reply = await conversation.create_message(druks_db, "a" * 20_001, role=MessageRole.ASSISTANT)
    post = msteams_delivery.post
    refusals = [DeliveryError("Teams HTTP 429")]

    async def refuse_the_second_piece_once(chat_id, text):
        if text == "a" and refusals:
            raise refusals.pop()
        return await post(chat_id, text)

    monkeypatch.setattr(msteams_delivery, "post", refuse_the_second_piece_once)
    with pytest.raises(DeliveryError):
        await MsteamsChannel.send_reply(druks_db, conversation, reply)

    await MsteamsChannel.send_reply(druks_db, conversation, reply)

    posts = [json.loads(request.content) for request in teams if "/activities" in request.url.path]
    assert [len(post["text"]) for post in posts] == [20_000, 1]
    assert reply.source_id == f"{CHAT}:2000"


async def test_delivery_reacts_with_eyes_to_the_persons_message(card, druks_db, teams):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    conversation = await create_conversation(druks_db, card, ana)
    await conversation.create_message(druks_db, "Hi", source_id=f"{CHAT}:1700000000001")
    # The second file of the same Teams message.
    await conversation.create_message(druks_db, "", source_id=f"{CHAT}:1700000000001;file=1")

    await service.acknowledge_pending(druks_db, conversation)

    assert [(request.method, request.url.path) for request in teams] == [
        (
            "PUT",
            f"/teams/v3/conversations/{CHAT}/activities/1700000000001/reactions/1f440_eyes",
        )
    ] * 2


async def create_agent(session, owner, name, *, is_private=False):
    return await Agent.create(
        session,
        owner=owner,
        name=name,
        description="",
        instructions="",
        skills=[],
        services=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        is_private=is_private,
    )


async def list_bodies(session, card) -> dict:
    """The bodies of the messages of each conversation on the card, by the person and the
    agent of the conversation."""
    bodies = {}
    for conversation in await Conversation.list_for_connection(session, card.id):
        await session.refresh(conversation, ["messages"])
        bodies[(conversation.user_id, conversation.agent_id)] = [
            message.body for message in conversation.messages
        ]
    return bodies


async def test_a_tag_in_a_team_channel_thread_reaches_the_persons_conversation_there(
    card, druks_db, druks_client, teams, delivery
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)

    await druks_client.post(WEBHOOK, json=channel_activity(), headers=sign())

    [conversation] = await Conversation.list_for_account(druks_db, ana)
    assert (conversation.user_id, conversation.thread_id) == (ANA, f"{TEAM}/{THREAD}")
    await druks_db.refresh(conversation, ["messages"])
    assert [(message.body, message.source_id) for message in conversation.messages] == [
        ("Read my runs", f"{THREAD}:1700000000001")
    ]
    delivery.assert_awaited_once()
    reply = await conversation.create_message(druks_db, "Done.", role=MessageRole.ASSISTANT)
    await MsteamsChannel.send_reply(druks_db, conversation, reply)
    assert read_posts(teams) == [(f"/emea/v3/conversations/{THREAD}/activities", "Done.")]


async def test_a_reply_with_no_tag_reaches_the_bot_only_once_the_person_turns_the_tag_off(
    card, druks_db, druks_client, teams, delivery
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)
    await druks_client.post(WEBHOOK, json=channel_activity(), headers=sign())
    [conversation] = await Conversation.list_for_account(druks_db, ana)

    await druks_client.post(
        WEBHOOK, json=channel_activity(None, id="1700000000002"), headers=sign()
    )
    await conversation.set_tag_required(druks_db, False)
    await druks_db.commit()
    await druks_client.post(
        WEBHOOK, json=channel_activity(None, id="1700000000003"), headers=sign()
    )
    await druks_client.post(
        WEBHOOK,
        json=channel_activity(
            None, id="1700000000004", **{"from": {"id": BEN, "aadObjectId": BEN_OBJECT_ID}}
        ),
        headers=sign(),
    )

    assert await list_bodies(druks_db, card) == {(ANA, None): ["Read my runs", "thanks"]}
    assert not read_posts(teams)


async def test_a_tag_with_an_agents_name_moves_the_thread_to_that_agent(
    card, druks_db, druks_client, teams, delivery
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ben = await Account.get_or_create(druks_db, "ben@example.com")
    await link_person(druks_db, ana)
    await link_person(druks_db, ben, object_id=BEN_OBJECT_ID)
    engineer = await create_agent(druks_db, ana, "Security engineer")
    await druks_db.commit()

    await druks_client.post(
        WEBHOOK, json=channel_activity(", Security engineer check this PR"), headers=sign()
    )
    await druks_client.post(
        WEBHOOK,
        json=channel_activity(
            "and the tests",
            id="1700000000002",
            **{"from": {"id": BEN, "aadObjectId": BEN_OBJECT_ID}},
        ),
        headers=sign(),
    )

    assert await list_bodies(druks_db, card) == {
        (ANA, engineer.id): [", Security engineer check this PR"],
        (BEN, engineer.id): ["and the tests"],
    }


async def test_a_tag_with_an_agents_name_reaches_that_agent_in_a_personal_chat(
    card, druks_db, druks_client, teams, delivery
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)
    engineer = await create_agent(druks_db, ana, "Security engineer")
    await druks_db.commit()
    mention = channel_activity()["entities"]

    await druks_client.post(
        WEBHOOK, json=message_activity(text="Security engineer check this PR"), headers=sign()
    )
    await druks_client.post(
        WEBHOOK,
        json=message_activity(
            id="1700000000002", text=f"{TAG} Security engineer check this PR", entities=mention
        ),
        headers=sign(),
    )

    assert await list_bodies(druks_db, card) == {
        (ANA, None): ["Security engineer check this PR"],
        (ANA, engineer.id): ["Security engineer check this PR"],
    }


async def test_a_tag_for_another_persons_private_agent_gets_a_refusal_in_the_thread(
    card, druks_db, druks_client, teams, delivery
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    ben = await Account.get_or_create(druks_db, "ben@example.com")
    await link_person(druks_db, ana)
    await create_agent(druks_db, ben, "Helper", is_private=True)
    await druks_db.commit()

    await druks_client.post(WEBHOOK, json=channel_activity("Helper check this"), headers=sign())

    assert read_posts(teams) == [
        (f"/emea/v3/conversations/{THREAD}/activities", PRIVATE_AGENT_MESSAGE)
    ]
    assert not await list_bodies(druks_db, card)
    delivery.assert_not_awaited()


async def test_an_unlinked_person_gets_a_note_in_the_thread_and_the_link_in_a_personal_chat(
    card, druks_db, druks_client, teams, delivery
):
    set_endpoint("https://druks.example")

    await druks_client.post(WEBHOOK, json=channel_activity(), headers=sign())

    [(note_path, note), (welcome_path, _), (link_path, sent)] = read_posts(teams)
    assert (note_path, note) == (
        f"/emea/v3/conversations/{THREAD}/activities",
        "Your Microsoft account is not connected to Druks yet. "
        "Connect it with the link in our personal chat.",
    )
    assert welcome_path == link_path == f"/emea/v3/conversations/{CHAT}/activities"
    assert json.loads(teams[1].content) == {"members": [{"id": ANA}], "tenantId": TENANT}
    operator = await Account.get_or_create(druks_db, "op@example.com")
    await link_person(druks_db, operator)
    linked = await druks_client.get(
        sent.partition("https://druks.example")[2], follow_redirects=False
    )
    [conversation] = await Conversation.list_for_account(druks_db, operator)
    assert linked.headers["location"] == f"/chat/{conversation.id}"
    assert conversation.thread_id == f"{TEAM}/{THREAD}"


async def test_the_link_of_a_tag_for_another_persons_private_agent_opens_the_chat_page(
    card, druks_db, druks_client, teams, delivery
):
    set_endpoint("https://druks.example")
    ben = await Account.get_or_create(druks_db, "ben@example.com")
    await create_agent(druks_db, ben, "Helper", is_private=True)
    await druks_db.commit()
    await druks_client.post(WEBHOOK, json=channel_activity("Helper check this"), headers=sign())
    link = read_posts(teams)[2][1].partition("https://druks.example")[2]
    operator = await Account.get_or_create(druks_db, "op@example.com")
    await link_person(druks_db, operator)

    response = await druks_client.get(link, follow_redirects=False)

    assert response.headers["location"] == "/chat"
    assert not await list_bodies(druks_db, card)


async def test_the_bot_welcomes_a_team_in_its_general_channel_when_it_joins(
    card, druks_client, teams
):
    joined = {
        "type": "conversationUpdate",
        "id": "f:1",
        "channelId": "msteams",
        "serviceUrl": SERVICE_URL,
        "from": {"id": ANA, "aadObjectId": ANA_OBJECT_ID},
        "conversation": {"id": TEAM, "conversationType": "channel"},
        "recipient": {"id": f"28:{CLIENT}", "name": "Druks"},
        "membersAdded": [{"id": f"28:{CLIENT}"}],
        "channelData": {
            "tenant": {"id": TENANT},
            "team": {"id": TEAM},
            "eventType": "teamMemberAdded",
        },
    }

    await druks_client.post(WEBHOOK, json=joined, headers=sign())
    await druks_client.post(WEBHOOK, json=joined, headers=sign())
    ben_joined = {**joined, "id": "f:2", "membersAdded": [{"id": BEN}]}
    await druks_client.post(WEBHOOK, json=ben_joined, headers=sign())

    [(path, welcome)] = read_posts(teams)
    assert path == f"/emea/v3/conversations/{TEAM}/activities"
    assert welcome.startswith("Hello, I am Druks")


def graph_message(message_id, author, html, **message) -> dict:
    return {
        "id": message_id,
        "messageType": "message",
        "createdDateTime": f"2026-12-14T10:00:0{message_id[-1]}Z",
        "deletedDateTime": None,
        "from": author,
        "body": {"contentType": "html", "content": html},
        **message,
    }


async def test_the_agent_reads_the_thread_from_graph(card, druks_db, teams, microsoft):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)
    conversation = await Conversation.get_or_create_for_user(
        druks_db,
        card,
        account_id=ana.id,
        source=ConversationSource.MSTEAMS,
        user_id=ANA,
        user_name="Ana Lima",
        user_phone="",
        thread_id=f"{TEAM}/{THREAD}",
    )
    reply = await conversation.create_message(druks_db, "Done.", role=MessageRole.ASSISTANT)
    reply.source_id = f"{THREAD}:1700000000003"
    await druks_db.commit()
    ana_author = {"user": {"id": ANA_OBJECT_ID, "displayName": "Ana Lima"}, "application": None}
    ben_author = {"user": {"id": BEN_OBJECT_ID, "displayName": "Ben Ode"}, "application": None}
    bot_author = {"user": None, "application": {"id": CLIENT, "displayName": "Druks"}}
    graph = "https://graph.microsoft.com/v1.0"
    microsoft.answers = [
        httpx.Response(
            200,
            json=graph_message(
                "1700000000000", ana_author, '<p><at id="0">Druks</at> read the logs</p>'
            ),
        ),
        httpx.Response(
            200,
            json={
                "value": [
                    graph_message("1700000000005", ben_author, "<p>Me &amp; Ana<br>agree</p>"),
                    graph_message("1700000000003", bot_author, "Done."),
                    graph_message("1700000000004", None, "", messageType="systemEventMessage"),
                ],
                "@odata.nextLink": f"{graph}/teams/{GROUP}/next",
            },
        ),
        httpx.Response(
            200,
            json={
                "value": [
                    graph_message(
                        "1700000000002", ben_author, "", deletedDateTime="2026-12-14T11:00:00Z"
                    ),
                ]
            },
        ),
    ]

    thread = await MsteamsChannel.read_thread(druks_db, conversation)

    assert [
        (post["user_name"], post["text"], post["is_from_you"], post["is_from_user"])
        for post in thread
    ] == [
        ("Ana Lima", "@Druks read the logs", False, True),
        ("Druks", "Done.", True, False),
        ("Ben Ode", "Me & Ana\nagree", False, False),
    ]
    assert [str(request.url).split("?")[0] for request in microsoft.requests[:2]] == [
        f"{graph}/teams/{GROUP}/channels/19%3Aroom%40thread.tacv2/messages/1700000000000",
        f"{graph}/teams/{GROUP}/channels/19%3Aroom%40thread.tacv2/messages/1700000000000/replies",
    ]
    assert {request.headers["Authorization"] for request in microsoft.requests} == {
        "Bearer at-graph"
    }


async def test_the_agent_in_a_team_channel_thread_reads_it_first(card, druks_db):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    personal = await create_conversation(druks_db, card, ana)
    thread = await Conversation.get_or_create_for_user(
        druks_db,
        card,
        account_id=ana.id,
        source=ConversationSource.MSTEAMS,
        user_id=ANA,
        user_name="Ana Lima",
        user_phone="",
        thread_id=f"{TEAM}/{THREAD}",
    )
    await druks_db.commit()
    await druks_db.refresh(personal, ["account"])
    await druks_db.refresh(thread, ["account"])

    _, personal_prompt, _ = await service.get_agent(druks_db, personal)
    _, thread_prompt, _ = await service.get_agent(druks_db, thread)

    assert "call chat_read_thread and read the thread" in thread_prompt
    assert "ask them to tag you in the answer" in thread_prompt
    assert "call chat_read_thread" not in personal_prompt


@pytest.fixture
async def thread(card, druks_db):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    return await create_conversation(druks_db, card, ana, thread_id=f"{TEAM}/{THREAD}")


async def post_notice(session, conversation, notice):
    message_id = await MsteamsChannel.post_buttons(session, conversation, notice)
    await notice.mark_delivered(message_id)
    await session.commit()


async def ask(session, conversation, *blocks, fields=(), question="Which plan?") -> Notification:
    stack = ui.Stack(blocks)
    text = stack.to_markdown()
    notice = await Notification.create(
        session,
        conversation_id=conversation.id,
        reason="question.asked",
        body=f"{text}\n\n{question}" if text else question,
        blocks=[block.model_dump(mode="json", by_alias=True) for block in blocks] or None,
        question_offset=len(text),
        actions=None if fields else [{"id": "1", "label": "Basic"}, {"id": "2", "label": "Pro"}],
        fields=[field.model_dump() for field in fields] or None,
    )
    await post_notice(session, conversation, notice)
    return notice


def card_body(request) -> list[dict]:
    [attachment] = json.loads(request.content)["attachments"]
    assert attachment["contentType"] == "application/vnd.microsoft.card.adaptive"
    return attachment["content"]["body"]


async def invoke(client, notice, button, *, data=None, **changes):
    chat_id, _, activity_id = notice.message_id.rpartition(":")
    activity = channel_activity() if chat_id == THREAD else message_activity()
    activity.update(
        type="invoke",
        name="adaptiveCard/action",
        replyToId=activity_id,
        # Teams adds the inputs to the data of the button.
        value={"action": {**button, "data": {**button.get("data", {}), **(data or {})}}},
    )
    activity.update(changes)
    return await client.post(WEBHOOK, json=activity, headers=sign())


async def run_started(started):
    await inspect.unwrap(started.args[0])(*started.args[1:], **started.kwargs)


async def test_a_personal_chat_choice_reaches_the_agent_and_replaces_the_buttons(
    card, druks_db, druks_client, teams, delivery
):
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await link_person(druks_db, ana)
    conversation = await create_conversation(druks_db, card, ana)
    notice = await ask(
        druks_db, conversation, question="Start **a plan**?\n\n- Name: a\\*b\n- Seats: 3"
    )
    assert notice.message_id == f"{CHAT}:2000"
    *question, buttons = card_body(teams[-1])
    # The question is Markdown, so its words keep their bold and their escapes.
    assert [part["text"] for part in question] == [
        "Start **a plan**?",
        "- Name: a\\*b\n- Seats: 3",
    ]
    assert [button["title"] for button in buttons["actions"]] == ["Basic", "Pro"]

    response = await invoke(druks_client, notice, buttons["actions"][1])

    assert response.status_code == 200
    assert response.json() == {
        "statusCode": 200,
        "type": "application/vnd.microsoft.activity.message",
        "value": "Druks has your answer.",
    }
    await druks_db.refresh(conversation, ["messages"])
    assert [message.body for message in conversation.messages] == ["Pro"]
    turn, edit = delivery.await_args_list
    assert turn.args == (service.deliver, conversation.id)
    assert edit.args == (replace_buttons, notice.id)
    await run_started(edit)
    assert (teams[-1].method, teams[-1].url.path) == (
        "PUT",
        f"/emea/v3/conversations/{CHAT}/activities/2000",
    )
    *prompt, outcome = card_body(teams[-1])
    assert (prompt, outcome["text"]) == (question, "Ana Lima chose Pro.")


async def test_two_clicks_in_a_thread_give_one_answer(
    thread, druks_db, druks_client, teams, delivery
):
    notice = await ask(druks_db, thread)
    assert notice.message_id == f"{THREAD}:1000"
    assert teams[0].url.path.endswith(f"/conversations/{THREAD}/activities")
    buttons = card_body(teams[0])[-1]["actions"]
    await invoke(druks_client, notice, buttons[0])
    second = await invoke(druks_client, notice, buttons[1])

    assert second.json()["value"] == "This notification was already acknowledged."
    await druks_db.refresh(thread, ["messages"])
    assert [message.body for message in thread.messages] == ["Basic"]


async def test_another_person_gets_the_reason_and_the_question_stays_open(
    thread, druks_db, druks_client, teams, delivery
):
    notice = await ask(druks_db, thread)
    button = card_body(teams[0])[-1]["actions"][0]
    response = await invoke(
        druks_client, notice, button, **{"from": {"id": BEN, "aadObjectId": BEN_OBJECT_ID}}
    )

    assert response.status_code == 200
    assert "Only the person of this conversation" in response.json()["value"]
    await druks_db.refresh(notice)
    assert not notice.is_acknowledged
    delivery.assert_not_awaited()
    assert len(teams) == 1


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"name": "other"}, 200),
        ({"channelData": {"tenant": {"id": "other"}}}, 200),
        ({"value": {"action": {"verb": "bad"}}}, 400),
    ],
)
async def test_the_webhook_ignores_other_invokes_and_refuses_a_bad_card_action(
    thread, druks_db, druks_client, teams, delivery, changes, code
):
    notice = await ask(druks_db, thread)
    button = card_body(teams[0])[-1]["actions"][0]
    response = await invoke(druks_client, notice, button, **changes)
    assert response.status_code == code
    if code == 200:
        assert response.json()["handled"] is False
    delivery.assert_not_awaited()


async def test_a_form_keeps_a_comma_in_an_option_and_accepts_a_missing_input(
    thread, druks_db, druks_client, teams, delivery
):
    fields = [
        ui.MultiSelectField(
            name="sites",
            label="Sites",
            is_required=True,
            options=[ui.Option("East", value="a,b"), ui.Option("West", value="c")],
        ),
        ui.CheckboxField(name="notify", label="Notify"),
        ui.TextAreaField(name="reason", label="Reason"),
    ]
    notice = await ask(druks_db, thread, fields=fields)
    _, sites, notify, reason, buttons = card_body(teams[0])
    assert sites["isMultiSelect"] and "isRequired" not in sites
    assert notify["type"] == "Input.Toggle"
    assert reason["isMultiline"] and reason["label"] == "Reason (optional)"
    [submit] = buttons["actions"]
    assert submit["title"] == "Submit"
    data = {"sites": ",".join(option["value"] for option in sites["choices"]), "notify": "false"}

    await invoke(druks_client, notice, submit, data=data)

    await druks_db.refresh(thread, ["messages"])
    assert [message.body for message in thread.messages] == [
        "Sites: East, West\nNotify: No\nReason: (no answer)"
    ]


@pytest.mark.parametrize(
    "field",
    [
        ui.TextAreaField(name="tags", label="Tags", is_list=True),
        ui.TextField(name="notes", label="Notes", value="x" * 50_000),
    ],
)
def test_the_channel_refuses_a_form_that_cannot_fit_or_has_no_input(field):
    with pytest.raises(FormError):
        MsteamsChannel.validate_fields([field.model_dump()])


async def approval(
    session, conversation, *blocks, gate="review", approves=None, can_request_changes=False
) -> Notification:
    controls = [{"id": "approve", "note_required": True}]
    reply_fields = ["action", "answers", "note"]
    if gate == "ask":
        controls = [
            {"id": "continue", "note_required": False},
            {"id": "stop", "note_required": False},
        ]
        reply_fields = ["answers"]
    if can_request_changes:
        controls.insert(1, {"id": "request_changes", "note_required": True})
        reply_fields.append("note")
    run = await seed_run(
        session,
        kind=Summarize.kind,
        state="parked",
        account_id=conversation.account_id,
        input_gate=gate,
        input_request={
            "presentation": "in_app",
            "approves": approves,
            "context": [
                block.model_dump(mode="json", by_alias=True, context={"action_url": "/review"})
                for block in blocks
            ],
            "controls": controls,
            "questions": [
                {"id": "plan", "prompt": "Which plan?", "options": [{"id": "pro", "label": "Pro"}]},
                {"id": "when", "prompt": "When?", "options": []},
            ],
            "reply_fields": reply_fields,
        },
    )
    run.conversation_id = conversation.id
    notice_id = await create_park_notification(
        session, run, None, conversation_id=conversation.id, deep_link=run.get_link()
    )
    notice = await session.get(Notification, notice_id)
    await post_notice(session, conversation, notice)
    return notice


async def test_a_thread_approval_needs_its_note_and_resumes_the_run_as_the_chat_account(
    thread, druks_db, druks_client, teams, delivery, monkeypatch
):
    resume = AsyncMock()
    monkeypatch.setattr(Run, "resume", resume)
    notice = await approval(druks_db, thread)
    plan, when, note, buttons = card_body(teams[0])[-4:]
    assert [field["id"] for field in (plan, when, note)] == [
        "question:plan",
        "question:when",
        "note",
    ]
    [approve] = buttons["actions"]
    refusal = await invoke(druks_client, notice, approve)
    assert "needs a note" in refusal.json()["value"]
    resume.assert_not_awaited()
    response = await invoke(
        druks_client, notice, approve, data={"question:plan": "pro", "note": "Today"}
    )

    assert response.status_code == 200
    resume.assert_awaited_once_with(
        action="approve", answers={"plan": "pro"}, note="Today", answered_by="ana@example.com"
    )
    await run_started(delivery.await_args)
    assert teams[-1].url.path.endswith(f"/conversations/{THREAD}/activities/1000")
    assert card_body(teams[-1])[-1]["text"] == (
        "Ana Lima chose Approve.\n\nWhich plan?: Pro\n\nWhen?: (no answer)\n\nNote: Today"
    )


@pytest.mark.parametrize("is_closed", [False, True], ids=["open", "closed"])
@pytest.mark.parametrize(
    "get_verb",
    [lambda token: encode_button(token, "approve"), lambda token: encode_action(token, 1)],
    ids=["choice", "action"],
)
async def test_a_click_on_the_question_that_a_newer_run_cancelled_shows_why_in_place_of_the_buttons(
    thread, druks_db, druks_client, teams, delivery, monkeypatch, get_verb, is_closed
):
    resume = AsyncMock()
    monkeypatch.setattr(Run, "resume", resume)
    archive = ui.Action(label="Archive", operation="archive_note", arguments={"note_id": 7})
    notice = await approval(druks_db, thread, archive)
    run = await druks_db.get(Run, notice.run_id)
    run.input_gate = None
    run.input_request = None
    run.failure = "A newer run replaced this run."
    await druks_db.execute(
        update(workflow_status)
        .where(workflow_status.c.workflow_uuid == run.id)
        .values(status="CANCELLED")
    )
    if is_closed:
        await notice.mark_acknowledged()
    await druks_db.commit()

    response = await invoke(druks_client, notice, {"verb": get_verb(notice.correlation_token)})

    assert response.json()["value"] == "A newer run replaced this run."
    # The click starts only the edit of its message, so it runs no action.
    [edit] = delivery.await_args_list
    assert (edit.args, edit.kwargs["outcome"]) == (
        (replace_buttons, notice.id),
        "A newer run replaced this run.",
    )
    resume.assert_not_awaited()


async def test_next_and_back_keep_an_answer_until_the_person_clears_it(
    thread, druks_db, druks_client, teams, delivery
):
    notice = await approval(druks_db, thread, gate="ask")
    first, buttons = card_body(teams[0])[-2:]
    assert first["id"] == "question:plan"
    await invoke(druks_client, notice, buttons["actions"][0], data={"question:plan": "pro"})
    await run_started(delivery.await_args)
    second, buttons = card_body(teams[-1])[-2:]
    assert second["id"] == "question:when"
    assert [action["title"] for action in buttons["actions"]] == ["Back", "Continue", "Stop"]
    await invoke(druks_client, notice, buttons["actions"][0])
    await run_started(delivery.await_args)
    first, buttons = card_body(teams[-1])[-2:]
    assert first["value"] == "pro"

    # Teams leaves out the input that the person cleared.
    await invoke(druks_client, notice, buttons["actions"][0])
    await druks_db.refresh(notice)
    assert notice.get_values({}) == {}


async def test_the_last_question_of_an_approval_takes_the_note_of_request_changes(
    thread, druks_db, druks_client, teams, delivery, monkeypatch
):
    resume = AsyncMock()
    monkeypatch.setattr(Run, "resume", resume)
    notice = await approval(
        druks_db, thread, gate="ask", approves="approval", can_request_changes=True
    )
    first, buttons = card_body(teams[0])[-2:]
    assert first["id"] == "question:plan"
    assert [action["title"] for action in buttons["actions"]] == ["Next", "Reject"]
    await invoke(druks_client, notice, buttons["actions"][0], data={"question:plan": "pro"})
    await run_started(delivery.await_args)
    when, note, buttons = card_body(teams[-1])[-3:]
    assert [when["id"], note["id"]] == ["question:when", "note"]
    assert [action["title"] for action in buttons["actions"]] == [
        "Back",
        "Approve",
        "Request changes",
        "Reject",
    ]

    request_changes = buttons["actions"][2]
    refusal = await invoke(druks_client, notice, request_changes)
    assert "needs a note" in refusal.json()["value"]
    resume.assert_not_awaited()
    await invoke(druks_client, notice, request_changes, data={"note": "Use the full name."})

    resume.assert_awaited_once_with(
        action="request_changes",
        answers={"plan": "pro"},
        note="Use the full name.",
        answered_by="ana@example.com",
    )


async def test_an_action_in_a_cell_asks_for_confirmation_before_it_runs(
    thread, druks_db, druks_client, teams, delivery, monkeypatch
):
    await link_person(druks_db, thread.account)
    archive = ui.Action(
        label="Archive",
        confirm="Archive this note?",
        operation="archive_note",
        arguments={"note_id": 7},
    )
    table = ui.Table(
        columns=[ui.TableColumn("Note"), ui.TableColumn("Action")],
        rows=[ui.TableRow(["Plan", ui.ControlsValue([archive])])],
    )
    notice = await approval(druks_db, thread, table)
    table = next(element for element in card_body(teams[0]) if element["type"] == "Table")
    [button] = table["rows"][1]["cells"][1]["items"][0]["actions"]
    assert (button["type"], button["title"]) == ("Action.ShowCard", "Archive")
    prompt, buttons = button["card"]["body"]
    assert prompt["text"] == "Archive this note?"
    [confirm] = buttons["actions"]
    assert confirm["type"] == "Action.Execute"
    route = AsyncMock(return_value=httpx.Response(204))
    monkeypatch.setattr("druks.notifications.clicks.call_route", route)

    response = await invoke(druks_client, notice, confirm)

    assert response.json()["value"] == "Druks runs the action."
    route.assert_not_awaited()
    await run_started(delivery.await_args)
    assert route.await_args.kwargs["account_id"] == thread.account_id
    await druks_db.refresh(notice)
    assert "ana@example.com ran Archive." in notice.body
    assert "ana@example.com ran Archive." in teams[-1].content.decode()


async def test_only_the_clicked_actions_fields_reach_its_route(
    thread, druks_db, druks_client, teams, delivery, monkeypatch
):
    await link_person(druks_db, thread.account)
    form = ui.Form(
        fields=[
            ui.CheckboxField(name="notify", label="Notify"),
            ui.MultiSelectField(
                name="sites", label="Sites", options=[ui.Option("Both", value="a,b")]
            ),
            ui.TextField(name="body", label="Note"),
            # A fact of the form has no name and sends nothing.
            ui.Fact("Written by", ui.TextValue("Ana")),
        ],
        action=ui.Action(label="Write", operation="write_note"),
    )
    notice = await approval(druks_db, thread, form, form)
    buttons = [part for part in card_body(teams[0]) if part["type"] == "ActionSet"]
    route = AsyncMock(return_value=httpx.Response(204))
    monkeypatch.setattr("druks.notifications.clicks.call_route", route)

    await invoke(
        druks_client,
        notice,
        buttons[1]["actions"][0],
        data={"1.body": "Other", "2.sites": "a%2Cb", "2.notify": "true", "note": "Today"},
    )
    await run_started(delivery.await_args)

    assert route.await_args.kwargs["json"] == {"body": "", "sites": ["a,b"], "notify": True}
    inputs = [part["id"] for part in card_body(teams[-1]) if part["type"].startswith("Input.")]
    assert inputs == ["1.notify", "1.sites", "1.body", "question:plan", "question:when", "note"]


@pytest.mark.parametrize(
    ("page", "label"),
    [
        ("https://druks.example/runs/run-1", "Open in Druks"),
        ("https://acme.example/pull/7", "https://acme.example/pull/7"),
    ],
    ids=["druks", "outside"],
)
async def test_only_a_link_to_druks_says_open_in_druks(thread, druks_db, teams, page, label):
    set_endpoint("https://druks.example")
    notice = await Notification.create(
        druks_db,
        conversation_id=thread.id,
        reason="gate.parked",
        body="Waiting for a review.",
        blocks=[ui.Text("Waiting for a review.").model_dump(mode="json", by_alias=True)],
        deep_link=page,
    )

    await post_notice(druks_db, thread, notice)

    assert card_body(teams[0])[-1]["text"] == f"[{label}]({page})"


async def test_an_unlinked_clicker_gets_the_connect_link_only_in_their_personal_chat(
    thread, druks_db, druks_client, teams, delivery
):
    set_endpoint("https://druks.example")
    action = ui.Action(label="Archive", operation="archive_note", arguments={"note_id": 7})
    notice = await approval(druks_db, thread, action)
    buttons = next(part for part in card_body(teams[0]) if part["type"] == "ActionSet")

    response = await invoke(druks_client, notice, buttons["actions"][0])

    assert "personal chat" in response.json()["value"]
    await run_started(delivery.await_args)
    assert json.loads(teams[1].content)["members"] == [{"id": ANA}]
    assert teams[2].url.path.endswith(f"/conversations/{CHAT}/activities")
    link = f"https://druks.example/api/oauth/microsoft_teams/connect?next=%2Fruns%2F{notice.run_id}"
    assert link in json.loads(teams[2].content)["text"]
    assert len(teams) == 3


async def test_only_the_clicker_gets_a_late_refusal_from_the_app(
    thread, druks_db, druks_client, teams, delivery, monkeypatch
):
    await link_person(druks_db, thread.account)
    action = ui.Action(label="Archive", operation="archive_note", arguments={"note_id": 7})
    notice = await approval(druks_db, thread, action)
    buttons = next(part for part in card_body(teams[0]) if part["type"] == "ActionSet")
    refusal = httpx.Response(403, json={"code": "DENIED", "message": "Only the owner can archive."})
    monkeypatch.setattr("druks.notifications.clicks.call_route", AsyncMock(return_value=refusal))

    await invoke(druks_client, notice, buttons["actions"][0])
    await run_started(delivery.await_args)

    _, personal, reason = teams
    assert json.loads(personal.content)["members"] == [{"id": ANA}]
    assert reason.url.path.endswith(f"/conversations/{CHAT}/activities")
    assert json.loads(reason.content)["text"] == "Only the owner can archive."


async def test_an_oversize_card_keeps_the_question_and_buttons_with_the_start_of_the_text(
    thread, druks_db, teams
):
    await ask(druks_db, thread, ui.Text("🌍" * 25_000))

    [post] = teams
    message = json.loads(post.content)
    assert message["textFormat"] == "extendedmarkdown"
    assert message["text"].startswith("🌍") and message["text"].endswith("…")
    assert len(post.content.decode().encode("utf-16-le")) <= 80 * 1024
    prompt, buttons = card_body(post)
    assert prompt["text"] == "Which plan?"
    assert [button["title"] for button in buttons["actions"]] == ["Basic", "Pro"]


@pytest.mark.parametrize("code", [400, 413])
async def test_a_refused_card_keeps_the_form_with_the_text(thread, druks_db, teams, refusals, code):
    refusals.append(code)
    facts = ui.Facts([ui.Fact("Owner", "Ana")])
    await ask(druks_db, thread, facts, fields=[ui.TextField(name="name", label="Name")])

    card, fallback = teams
    assert card.url == fallback.url
    assert card_body(card)[0]["type"] == "FactSet"
    assert json.loads(fallback.content)["text"] == facts.to_markdown()
    assert card_body(fallback) == card_body(card)[1:]


async def test_a_second_refusal_leaves_a_short_reason_for_the_outbox(
    thread, druks_db, teams, refusals
):
    refusals.extend([413, 400])
    with pytest.raises(DeliveryError) as failure:
        await ask(druks_db, thread, ui.Text("Private data"))

    assert len(teams) == 2
    assert str(failure.value) == "Delivery failed: Teams HTTP 400."


async def test_a_large_review_keeps_the_form_and_all_its_buttons_in_order(thread, druks_db, teams):
    set_endpoint("https://druks.example")
    actions = [ui.Action(label=f"Write {number}", operation="write_note") for number in range(7)]
    form = ui.Form(
        fields=[ui.TextField(name="body", label="Note")],
        action=actions[0],
        extra_actions=actions[1:],
    )
    notice = await approval(druks_db, thread, ui.Text("x" * 50_000), form)

    [post] = teams
    assert json.loads(post.content)["text"].endswith(f"…\n{notice.deep_link}")
    field, first, second, *approval_inputs = card_body(post)
    assert field["id"] == "2.body"
    assert [button["title"] for button in first["actions"]] == [
        f"Write {number}" for number in range(6)
    ]
    assert [button["title"] for button in second["actions"]] == ["Write 6"]
    assert approval_inputs[-1]["actions"][0]["title"] == "Approve"


async def test_a_question_closed_before_delivery_shows_no_buttons(thread, druks_db, teams):
    notice = await Notification.create(
        druks_db,
        conversation_id=thread.id,
        reason="question.asked",
        body="Plans\n\nWhich plan?",
        question_offset=len("Plans"),
        actions=[{"id": "1", "label": "Basic"}, {"id": "2", "label": "Pro"}],
    )
    await notice.mark_acknowledged()
    await post_notice(druks_db, thread, notice)

    [post] = teams
    assert json.loads(post.content)["text"] == "Plans"
    assert [part["text"] for part in card_body(post)] == ["Which plan?", "This question is closed."]


async def test_a_written_answer_closes_the_question_in_its_thread(thread, druks_db, teams):
    notice = await ask(druks_db, thread)
    await notice.mark_acknowledged()
    await MsteamsChannel.remove_buttons(druks_db, thread, notice)

    _, edit = teams
    assert (edit.method, edit.url.path) == (
        "PUT",
        f"/teams/v3/conversations/{THREAD}/activities/1000",
    )
    assert [part["text"] for part in card_body(edit)] == ["Which plan?", "This question is closed."]


async def test_a_dashboard_answer_removes_the_actions_and_approval_inputs(thread, druks_db, teams):
    action = ui.Action(label="Archive", operation="archive_note", arguments={"note_id": 7})
    notice = await approval(druks_db, thread, action)
    await inspect.unwrap(close_notifications)(notice.run_id, notice.run_parked_at.isoformat())

    post, edit = teams
    assert edit.method == "PUT" and edit.url.path == f"{post.url.path}/1000"
    body = card_body(edit)
    assert body[-1]["text"] == "This question is closed."
    assert all(part["type"] not in ("ActionSet", "Input.Text", "Input.ChoiceSet") for part in body)


async def test_a_reply_draws_headings_tables_quotes_and_code_in_order(thread, druks_db, teams):
    text = "# Plan\n\n| Part | Count |\n| --- | ---: |\n| Fan | 2 |\n\n> Ready\n\n```\na\nb\n```"
    reply = await thread.create_message(
        druks_db,
        text,
        role=MessageRole.ASSISTANT,
        blocks=[ui.Text("[Ana](https://example.com)").model_dump()],
    )
    await MsteamsChannel.send_reply(druks_db, thread, reply)

    [post] = teams
    assert json.loads(post.content)["summary"].startswith("# Plan")
    heading, table, quote, code, plain = card_body(post)
    assert (heading["style"], heading["text"]) == ("heading", "Plan")
    assert table["rows"][1]["cells"][0]["items"][0]["text"] == "Fan"
    assert quote["style"] == "emphasis"
    assert (code["type"], code["codeSnippet"]) == ("CodeBlock", "a\nb")
    assert (code["fallback"]["fontType"], code["fallback"]["text"]) == ("Monospace", "a\n\nb")
    assert plain["text"] == r"\[Ana\](https://example.com)"
    assert reply.source_id == f"{THREAD}:1000"


@pytest.mark.parametrize(("kind", "point"), [("pie", 0), ("pie", -1), ("line", None)])
async def test_teams_keeps_gaps_and_signed_pies_in_a_table(thread, druks_db, teams, kind, point):
    chart = ui.Chart(
        kind=kind,
        title="Answers",
        categories=["Web", "Mail"],
        series=[ui.ChartSeries(label="Replies", points=[10, point])],
    )
    await ask(druks_db, thread, chart)
    body = card_body(teams[0])[0]
    assert body["type"] == "Container"
    assert body["items"][1]["type"] == "Table"


async def test_a_table_and_a_chart_keep_their_values_and_the_chart_has_a_text_form(
    thread, druks_db, teams
):
    table = ui.Table(
        columns=[ui.TableColumn("Weight")], rows=[ui.TableRow([ui.NumberValue(15, unit="kg")])]
    )
    chart = ui.Chart(
        kind="bar",
        title="Builds",
        categories=["Day"],
        series=[ui.ChartSeries(label="OK", points=[7])],
    )
    await ask(druks_db, thread, table, chart)

    grid, bars, *_ = card_body(teams[0])
    assert grid["firstRowAsHeaders"]
    [number] = grid["rows"][1]["cells"][0]["items"]
    assert (number["text"], number["horizontalAlignment"]) == ("15 kg", "Right")
    assert (bars["type"], bars["data"]) == ("Chart.VerticalBar", [{"x": "Day", "y": 7}])
    title, values = bars["fallback"]["items"]
    assert (title["text"], values["type"]) == ("Builds", "Table")


@pytest.mark.usefixtures("tmp_data_dir")
async def test_a_druks_image_does_not_use_the_text_budget(thread, druks_db, teams):
    photo = await File.create(
        name="rack.png",
        content_type="image/png",
        content=b"a" * 90_000,
        app="field_notes",
        uploaded_by=None,
    )
    await ask(druks_db, thread, ui.Image(url=photo.url, alternative_text="Rack", caption="Rear"))

    image, caption, *_ = card_body(teams[0])
    assert image["url"].startswith("data:image/png;base64,")
    assert (image["altText"], caption["text"]) == ("Rack", "Rear")


async def test_the_agent_reads_the_card_in_its_own_thread_message(
    thread, druks_db, teams, microsoft
):
    table = ui.Table(columns=[ui.TableColumn("Part")], rows=[ui.TableRow(["Fan"])])
    await ask(druks_db, thread, ui.Facts([ui.Fact("Owner", "Ana")]), table)
    [attachment] = json.loads(teams[0].content)["attachments"]
    attachment["content"] = json.dumps(attachment["content"])
    bot = {"user": None, "application": {"id": CLIENT, "displayName": "Druks"}}
    microsoft.answers = [
        httpx.Response(200, json=graph_message("1700000000000", bot, "Read this.")),
        httpx.Response(
            200, json={"value": [graph_message("1000", bot, "", attachments=[attachment])]}
        ),
    ]

    _, reply = await MsteamsChannel.read_thread(druks_db, thread)

    assert reply["is_from_you"]
    assert reply["text"] == "Owner: Ana\nPart\nFan\nWhich plan?\nBasic\nPro"
