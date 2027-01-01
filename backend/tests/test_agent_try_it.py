from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import (
    IDENTITY_HEADER,
    connect_anthropic_subscription,
    seed_call,
    seed_note_run,
)
from dbos import DBOS
from druks.accounts.models import Account
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.chat import service
from druks.chat.bridge import Bridge
from druks.chat.constants import CONVERSATION_HEADER
from druks.chat.enums import MessageState
from druks.chat.models import Conversation, Reminder
from druks.lessons.enums import LessonState
from druks.lessons.models import Lesson
from druks.redis import close_client
from druks.sandbox.models import SandboxIdentity
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.skills.datastructures import InstalledSkill
from druks.skills.models import SkillCollection
from druks.testing import asgi_client, configure_app_for_test, make_settings
from test_agents import AGENT


@pytest.fixture
async def editor(druks_db):
    await Account.get_or_create(druks_db, "admin@example.com")
    subscription = await connect_anthropic_subscription("owner@example.com")
    return await Account.get(druks_db, id=subscription.account_id)


@pytest.fixture
def app(tmp_path):
    return configure_app_for_test(
        settings=make_settings(
            tmp_path,
            identity={"mode": "header", "header": IDENTITY_HEADER},
            urls={"webhook_host": "hooks.example.com", "endpoint": ""},
        ),
        authenticated=False,
    )


@pytest.fixture
async def client(app, editor, monkeypatch):
    monkeypatch.setattr(DBOS, "start_workflow_async", AsyncMock())
    try:
        async with asgi_client(app) as client:
            client.headers.update({IDENTITY_HEADER: editor.username})
            yield client
    finally:
        await close_client()


@pytest.mark.parametrize(
    ("saved", "private"), [(False, False), (True, True)], ids=["new-public", "edit-private"]
)
async def test_a_real_turn_uses_the_draft_and_keeps_the_saved_agent_unchanged(
    druks_db, editor, client, monkeypatch, saved, private
):
    await SkillCollection.create(
        druks_db,
        source="https://example.com/skills",
        name="Reviews",
        skills=[
            InstalledSkill(name="review", description="Review", path="/review", content_hash="1")
        ],
    )
    shared_key = await VaultSecret.paste(
        druks_db, Audience.provider("anthropic"), "sk-shared", pasted_by=editor
    )
    published = {**AGENT, "effort": "low"}
    agent_id = (await client.post("/api/agents", json=published)).json()["id"] if saved else None
    url = f"/api/agents/previews/{agent_id}" if saved else "/api/agents/previews"
    draft = {
        **AGENT,
        "instructions": "Answer with the word marmalade.",
        "skills": ["review"],
        "services": [],
        "ownerId": editor.id,
        "model": "anthropic/claude-sonnet-4-6",
        "effort": "max",
        "isPrivate": private,
    }
    started = await client.post(url, json={"draft": draft, "body": "Hello"})
    assert started.status_code == 200
    conversation = await Conversation.get_or_none(druks_db, started.json()["id"])
    assert (conversation.agent.kind, conversation.agent.published_id) == ("draft", agent_id)
    assert conversation.scoped_to == f"agent:{conversation.agent_id}"
    identity, _ = await SandboxIdentity.create(
        druks_db,
        account_id=editor.id,
        run_id=None,
        scoped_to=conversation.scoped_to,
        secret_refs=[],
        secrets_hash="",
    )
    await identity.bind("test-host")
    host = SimpleNamespace(
        id="test-host",
        ssh_username="druks",
        aclose=AsyncMock(),
        upload_dir=AsyncMock(),
        exec=AsyncMock(return_value=SimpleNamespace(stdout="", returncode=0)),
    )
    sandbox = AsyncMock(return_value=(host, identity))
    monkeypatch.setattr(service, "get_sandbox", sandbox)
    monkeypatch.setattr(service.sandbox_client, "set_expiry", AsyncMock())
    starts = []

    async def request(self, method, **values):
        if method == "start":
            starts.append(values)
        return {"status": "missing", "sessionId": ""}

    async def answer(session, conversation, message, bridge, naming=None):
        bridge.events = AsyncMock(
            side_effect=[
                [
                    {
                        "sequence": 1,
                        "messageId": message.id,
                        "notification": {
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": "marmalade"},
                            },
                        },
                    },
                ],
                [],
            ]
        )
        await service.finish_turn(
            session,
            conversation,
            message,
            bridge,
            {
                "harness": "claude",
                "status": "replied",
                "archivePath": "",
                "cost": 0,
                "costBefore": 0,
                "usage": {},
            },
        )

    monkeypatch.setattr(Bridge, "request", request)
    monkeypatch.setattr(service, "follow_turn", answer)
    await service.deliver_pending(druks_db, conversation)
    config = sandbox.await_args.kwargs["config"]
    assert config.billing == ("subscription" if private else "api_key")
    assert config.charged_account_id == (editor.id if private else None)
    if not private:
        assert config.api_key.id == shared_key.id
    assert (config.model, config.effort) == (draft["model"], draft["effort"])
    assert sandbox.await_args.args[1].account_id == editor.id
    assert f"You are {draft['name']}." in str(starts[0])
    assert draft["instructions"] in str(starts[0])
    host.upload_dir.assert_awaited_once()
    assert host.upload_dir.await_args.kwargs["members"] == ["review"]
    thread = (await client.get(f"/api/apps/chat/conversations/{conversation.id}")).json()
    assert thread["messages"][-1]["body"] == "marmalade"
    reopened = await client.get(f"/api/agents/previews/{agent_id or conversation.agent_id}")
    assert reopened.json()["id"] == conversation.id
    assert (await client.get("/api/apps/chat/conversations")).json() == []
    listed = (await client.get("/api/agents")).json()
    assert [each["id"] for each in listed] == ([agent_id] if saved else [])
    if saved:
        assert {field: listed[0][field] for field in published} == published


async def test_a_preview_reads_the_accepted_lessons_of_the_agent_that_its_draft_edits(
    druks_db, editor, client, monkeypatch
):
    agent = (await client.post("/api/agents", json={**AGENT, "isPrivate": True})).json()
    for text, state in (
        ("Cite the line.", LessonState.ACCEPTED),
        ("Be terse.", LessonState.RETIRED),
    ):
        druks_db.add(Lesson(agent_id=agent["id"], text=text, state=state, corrected_by=editor.id))
    await druks_db.commit()
    draft = {**AGENT, "ownerId": editor.id, "isPrivate": True}
    preview = (
        await client.post(
            f"/api/agents/previews/{agent['id']}", json={"draft": draft, "body": "Hello"}
        )
    ).json()
    conversation = await Conversation.get_or_none(druks_db, preview["id"])
    prompts = []

    async def send_turn(session, _conversation, message, *, prompt, **values):
        prompts.append(prompt)
        message.state = MessageState.REPLIED
        await session.commit()

    host = SimpleNamespace(aclose=AsyncMock())
    monkeypatch.setattr(service, "get_sandbox", AsyncMock(return_value=(host, None)))
    monkeypatch.setattr(service, "send_turn", send_turn)

    await service.deliver_pending(druks_db, conversation)

    [prompt] = prompts
    assert "- Cite the line." in prompt
    assert "Be terse." not in prompt


async def test_only_who_can_change_and_talk_to_an_agent_previews_its_draft(
    druks_db, editor, client
):
    agent = (await client.post("/api/agents", json={**AGENT, "isPrivate": True})).json()
    draft = {**AGENT, "ownerId": editor.id, "isPrivate": True}
    preview = (
        await client.post(f"/api/agents/previews/{agent['id']}", json={"draft": draft})
    ).json()
    for email in ("admin@example.com", "coworker@example.com"):
        other = await Account.get_or_create(druks_db, email)
        headers = {IDENTITY_HEADER: other.username}
        assert (
            await client.get(f"/api/apps/chat/conversations/{preview['id']}", headers=headers)
        ).status_code == 404
        assert (
            await client.get(f"/api/agents/previews/{preview['agentId']}", headers=headers)
        ).json() is None
        refused = await client.post(
            f"/api/agents/previews/{agent['id']}",
            json={"draft": {**draft, "isPrivate": False}},
            headers=headers,
        )
        assert refused.status_code == 404
    admin = {IDENTITY_HEADER: "admin@example.com"}
    public = (await client.post("/api/agents", json={**AGENT, "name": "Public"})).json()
    url = f"/api/agents/previews/{public['id']}"
    refused = await client.post(url, json={"draft": draft}, headers=admin)
    assert refused.status_code == 403
    assert PRIVATE_AGENT_MESSAGE.format(owner=editor.username) in refused.text
    shared = {"draft": {**draft, "isPrivate": False}}
    assert (await client.post(url, json=shared, headers=admin)).status_code == 200
    saved = await Agent.get(druks_db, id=public["id"])
    saved.is_private = True
    await druks_db.commit()
    assert (await client.post(url, json=shared, headers=admin)).status_code == 404


async def test_a_message_keeps_its_draft_until_the_turn_ends_and_next_message_uses_edits(
    druks_db, editor, client
):
    draft = {**AGENT, "ownerId": editor.id, "isPrivate": True}
    first = (
        await client.post("/api/agents/previews", json={"draft": draft, "body": "First"})
    ).json()
    url = f"/api/agents/previews/{first['agentId']}"
    changed = {**draft, "instructions": "A different instruction"}
    assert (await client.post(url, json={"draft": changed, "body": "Second"})).status_code == 409
    conversation = await Conversation.get_or_none(druks_db, first["id"])
    assert conversation.agent.instructions == draft["instructions"]
    message = await conversation.get_unanswered_message(druks_db)
    assert (
        await client.post(
            f"/api/apps/chat/conversations/{conversation.id}/messages", json={"body": "No draft"}
        )
    ).status_code == 409
    message.state = MessageState.REPLIED
    await druks_db.commit()
    assert (await client.post(url, json={"draft": changed, "body": "Second"})).status_code == 200
    await druks_db.refresh(conversation.agent)
    assert conversation.agent.instructions == changed["instructions"]


@pytest.mark.parametrize("action", ["restart", "delete"])
async def test_clearing_a_preview_stops_its_active_runs(
    druks_db, editor, client, monkeypatch, direct_steps, action
):
    draft = {**AGENT, "ownerId": editor.id}
    first = (
        await client.post("/api/agents/previews", json={"draft": draft, "body": "Hello"})
    ).json()
    url = f"/api/agents/previews/{first['agentId']}"
    old = await Conversation.get_or_none(druks_db, first["id"])
    runs = []
    for state in ("running", "parked", "scheduled", "finished"):
        run = await seed_note_run(
            druks_db,
            account_id=editor.id,
            state=state,
            input_gate="approve" if state == "parked" else None,
            input_request={"presentation": "in_app", "label": "Approve?"}
            if state == "parked"
            else None,
        )
        run.conversation_id = old.id
        runs.append(run)
    identity, _ = await SandboxIdentity.create(
        druks_db,
        account_id=editor.id,
        run_id=None,
        scoped_to=old.scoped_to,
        secret_refs=[],
        secrets_hash="",
    )
    await identity.bind("test-host")
    await druks_db.commit()
    release = AsyncMock()
    monkeypatch.setattr(service.sandbox_client, "release", release)
    if action == "restart":
        fresh = (
            await client.post(
                url, json={"draft": {**draft, "model": "model-being-edited"}, "startOver": True}
            )
        ).json()
        assert fresh["id"] != old.id
        assert fresh["messages"] == []
        conversation = await Conversation.get_or_none(druks_db, fresh["id"])
        assert conversation.scoped_to == old.scoped_to
        release.assert_not_awaited()
    else:
        assert (await client.delete(url)).status_code == 204
        assert (await client.get(url)).json() is None
        release.assert_awaited_once_with(host_id="test-host")
    for run in runs:
        await druks_db.refresh(run)
    assert [run.state for run in runs] == ["cancelled", "cancelled", "cancelled", "finished"]
    assert (await client.get(f"/api/apps/chat/conversations/{old.id}")).json()["deletedAt"]


async def test_preview_cost_and_work_stay_out_of_agent_reads(druks_db, editor, client, monkeypatch):
    agent = (await client.post("/api/agents", json=AGENT)).json()
    draft = {**AGENT, "ownerId": editor.id}
    preview = (
        await client.post(
            f"/api/agents/previews/{agent['id']}", json={"draft": draft, "body": "Test"}
        )
    ).json()
    conversation = await Conversation.get_or_none(druks_db, preview["id"])
    message = await conversation.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    bridge = Bridge(None)
    events = [
        {
            "sequence": sequence,
            "messageId": message.id,
            "notification": {
                "sessionId": "session",
                "update": {"sessionUpdate": "usage_update", "used": 100, "size": 200_000},
            },
        }
        for sequence in (1, 2)
    ]
    bridge.events = AsyncMock(side_effect=[events[:1], events[1:], events, []])
    status = {
        "harness": "claude",
        "messageId": message.id,
        "epoch": "test",
        "archivePath": "",
        "costBefore": 0,
        "usage": {},
    }
    bridge.request = AsyncMock(
        side_effect=[
            {**status, "status": "running", "sequence": 1, "cost": 1.0},
            {**status, "status": "replied", "sequence": 2, "cost": 3.5},
        ]
    )
    publish = AsyncMock(wraps=service.publish)
    monkeypatch.setattr(service, "publish", publish)
    await service.follow_turn(druks_db, conversation, message, bridge)
    assert [
        call.args[1]["costUsd"]
        for call in publish.await_args_list
        if call.args[1]["type"] == "cost"
    ] == [1.0, 3.5]
    assert message.cost_usd == 3.5
    run = await seed_note_run(druks_db, account_id=editor.id, state="running")
    run.conversation_id = conversation.id
    (await seed_call(druks_db, run, "summarize")).cost_usd = 8
    await druks_db.commit()
    monkeypatch.setattr(DBOS, "list_schedules_async", AsyncMock(return_value=[]))
    assert (await client.get(f"/api/apps/chat/conversations/{conversation.id}")).json()[
        "costUsd"
    ] == 3.5
    detail = (await client.get(f"/api/agents/{agent['id']}")).json()
    assert detail["activity"] == {"runs": 0, "people": 0, "lastAskAt": None, "costUsd": 0}
    assert (await client.get(f"/api/agents/{agent['id']}/conversations")).json() == []
    usage = (await client.get(f"/api/agents/{agent['id']}/usage")).json()
    assert usage["conversations"] == []
    assert usage["runs"] == {"running": 0, "waiting": 0, "waitingForYou": 0}


async def test_three_tools_are_refused_for_a_preview(druks_db, editor, client):
    preview = (
        await client.post("/api/agents/previews", json={"draft": {**AGENT, "ownerId": editor.id}})
    ).json()
    headers = {CONVERSATION_HEADER: preview["id"]}
    tools = {
        "create_schedule": (
            "POST",
            "/api/schedules",
            {
                "tool": "chat_run_task",
                "arguments": {"task": "Review"},
                "for_each": [],
                "cron": "0 9 * * *",
            },
        ),
        "change_schedule": (
            "PUT",
            "/api/schedules/missing",
            {
                "tool": "chat_run_task",
                "arguments": {"task": "Review"},
                "for_each": [],
                "cron": "0 9 * * *",
            },
        ),
        "chat_create_reminder": (
            "POST",
            "/api/apps/chat/reminders",
            {"body": "Hello", "delay_seconds": 5},
        ),
    }
    for method, url, body in tools.values():
        refused = await client.request(method, url, json=body, headers=headers)
        assert refused.status_code == 404
        assert refused.json()["code"] == "TOOL_NOT_AVAILABLE"
    assert await Reminder.list_for_account(druks_db, editor.id) == []
