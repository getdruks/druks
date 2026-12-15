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
from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.chat import service
from druks.chat.channels.msteams.channel import MsteamsChannel
from druks.chat.channels.msteams.constants import LINK_KEY
from druks.chat.enums import ConversationSource, MessageRole
from druks.chat.models import Conversation
from druks.files.storage import get_file_storage
from druks.redis import get_client
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services.microsoft_teams import MicrosoftTeams
from druks.services.microsoft_teams.services import SERVICE_URL_KEY
from druks.services.microsoft_teams.webhooks import FILE_DOWNLOAD_INFO, KEYS_KEY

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
def teams(monkeypatch):
    """Answer the bot's calls to Teams locally, and record each request. Teams gives the
    one chat of the bot with Ana, and numbers the messages that the bot posts."""
    requests = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        if request.url.path.endswith("/v3/conversations"):
            return httpx2.Response(200, json={"id": CHAT})
        if "/v3/teams/" in request.url.path:
            return httpx2.Response(200, json={"id": TEAM, "aadGroupId": GROUP})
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
