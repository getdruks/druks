import inspect
from datetime import timedelta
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
from druks.accounts.models import Account, PersonalAccessToken
from druks.agents.constants import PRIVATE_AGENT_MESSAGE
from druks.agents.models import Agent
from druks.chat import service, sockets
from druks.chat.bridge import Bridge
from druks.chat.constants import CANCEL_TURNS_WORKFLOW, CONVERSATION_HEADER
from druks.chat.enums import MessageState
from druks.chat.exceptions import ChatAgentRefusedError
from druks.chat.models import Conversation, Reminder
from druks.chat.workflows import RunInstruction
from druks.database import session_scope
from druks.durable.dbos_state import workflow_status
from druks.durable.models import Run
from druks.events.models import Event
from druks.models import Base
from druks.redis import close_client
from druks.sandbox.models import SandboxIdentity
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.skills.datastructures import InstalledSkill
from druks.skills.models import SkillCollection
from druks.testing import asgi_client, configure_app_for_test, make_settings, run_workflow
from druks.workflows import _CONVERSATION_INPUT_KEY, FatalError
from druks_field_notes.workflows import Summarize
from sqlalchemy import func, select
from starlette.websockets import WebSocket
from test_agents import AGENT
from test_mcp_endpoint import _client, live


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
    agent_id = (await client.post("/api/agents", json=AGENT)).json()["id"] if saved else None
    key = agent_id or "new-draft"
    draft = {
        **AGENT,
        "instructions": "Answer with the word marmalade.",
        "skills": ["review"],
        "ownerId": editor.id,
        "model": "anthropic/claude-sonnet-4-6",
        "isPrivate": private,
    }
    started = await client.post(
        f"/api/agents/previews/{key}", json={"draft": draft, "agentId": agent_id, "body": "Hello"}
    )
    assert started.status_code == 200
    conversation = await Conversation.get_or_none(druks_db, started.json()["id"])
    assert (conversation.agent.kind, conversation.agent.published_id) == ("draft", agent_id)
    assert conversation.sandbox_scope == f"agent:{conversation.agent_id}"
    identity, _ = await SandboxIdentity.create(
        druks_db,
        account_id=editor.id,
        run_id=None,
        scoped_to=conversation.sandbox_scope,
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
    assert config.model == draft["model"]
    assert sandbox.await_args.args[1] == editor.id
    assert draft["instructions"] in str(starts[0])
    host.upload_dir.assert_awaited_once()
    assert host.upload_dir.await_args.kwargs["members"] == ["review"]
    thread = (await client.get(f"/api/chat/conversations/{conversation.id}")).json()
    assert thread["messages"][-1]["body"] == "marmalade"
    assert (await client.get(f"/api/agents/previews/{key}")).json()["id"] == conversation.id
    assert (await client.get("/api/chat/conversations")).json() == []
    listed = (await client.get("/api/agents")).json()
    assert [each["id"] for each in listed] == ([agent_id] if saved else [])
    if saved:
        assert {field: listed[0][field] for field in AGENT} == AGENT


async def test_access_requires_the_creator_and_talk_access_to_both_saved_agent_and_draft(
    druks_db, editor, client, app
):
    agent = (await client.post("/api/agents", json={**AGENT, "isPrivate": True})).json()
    draft = {**AGENT, "ownerId": editor.id, "isPrivate": True}
    preview = (
        await client.post(
            f"/api/agents/previews/{agent['id']}", json={"draft": draft, "agentId": agent["id"]}
        )
    ).json()
    for email in ("admin@example.com", "coworker@example.com"):
        other = await Account.get_or_create(druks_db, email)
        headers = {IDENTITY_HEADER: other.username}
        assert (
            await client.get(f"/api/chat/conversations/{preview['id']}", headers=headers)
        ).status_code == 404
        assert (
            await client.post(
                f"/api/chat/conversations/{preview['id']}/messages",
                json={"body": "Hi"},
                headers=headers,
            )
        ).status_code == 404
        refused = await client.post(
            f"/api/agents/previews/{agent['id']}",
            json={"draft": {**draft, "isPrivate": False}, "agentId": agent["id"]},
            headers=headers,
        )
        assert refused.status_code in (403, 404)
    admin = await Account.get(druks_db, username="admin@example.com")
    public = (await client.post("/api/agents", json={**AGENT, "name": "Public"})).json()
    refused = await client.post(
        f"/api/agents/previews/{public['id']}",
        json={"draft": draft, "agentId": public["id"]},
        headers={IDENTITY_HEADER: admin.username},
    )
    assert refused.status_code == 403
    assert PRIVATE_AGENT_MESSAGE in refused.text
    accepted = await client.post(
        f"/api/agents/previews/{public['id']}",
        json={"draft": {**draft, "isPrivate": False}, "agentId": public["id"], "body": "Hi"},
        headers={IDENTITY_HEADER: admin.username},
    )
    assert accepted.status_code == 200
    saved = await Agent.get(druks_db, id=public["id"])
    saved.is_private = True
    await druks_db.commit()
    refused_read = await client.get(
        f"/api/agents/previews/{public['id']}", headers={IDENTITY_HEADER: admin.username}
    )
    assert refused_read.status_code == 403
    assert PRIVATE_AGENT_MESSAGE in refused_read.text
    conversation = await Conversation.get_or_none(druks_db, accepted.json()["id"])
    with pytest.raises(ChatAgentRefusedError, match=PRIVATE_AGENT_MESSAGE) as refused_turn:
        await service.deliver_pending(druks_db, conversation)
    assert not refused_turn.value.is_retryable
    sent = []

    async def send(message):
        sent.append(message)

    socket = WebSocket(
        {
            "type": "websocket",
            "app": app,
            "headers": [
                (b"host", b"testserver"),
                (b"origin", b"http://testserver"),
                (IDENTITY_HEADER.lower().encode(), admin.username.encode()),
            ],
        },
        receive=AsyncMock(),
        send=send,
    )
    await sockets.conversation_socket(socket, conversation.id)
    assert sent == [{"type": "websocket.close", "code": 1008, "reason": ""}]
    stream = SimpleNamespace(app=app, close=AsyncMock(), send_json=AsyncMock())
    await sockets.stream_conversation(stream, conversation.id, admin)
    stream.close.assert_awaited_once_with(code=1008)
    stream.send_json.assert_not_awaited()


async def test_a_message_keeps_its_draft_until_the_turn_ends_and_next_message_uses_edits(
    druks_db, editor, client
):
    draft = {**AGENT, "ownerId": editor.id, "isPrivate": True}
    first = (
        await client.post("/api/agents/previews/draft", json={"draft": draft, "body": "First"})
    ).json()
    changed = {**draft, "instructions": "A different instruction"}
    assert (
        await client.post("/api/agents/previews/draft", json={"draft": changed, "body": "Second"})
    ).status_code == 409
    conversation = await Conversation.get_or_none(druks_db, first["id"])
    assert conversation.agent.instructions == draft["instructions"]
    message = await conversation.get_unanswered_message(druks_db)
    assert (
        await client.post(
            f"/api/chat/conversations/{conversation.id}/messages", json={"body": "No draft"}
        )
    ).status_code == 409
    message.state = MessageState.REPLIED
    await druks_db.commit()
    assert (
        await client.post("/api/agents/previews/draft", json={"draft": changed, "body": "Second"})
    ).status_code == 200
    await druks_db.refresh(conversation.agent)
    assert conversation.agent.instructions == changed["instructions"]


@pytest.mark.parametrize("action", ["restart", "delete"])
async def test_clearing_a_preview_stops_its_turn_and_active_runs(
    druks_db, editor, client, monkeypatch, direct_steps, action
):
    draft = {**AGENT, "ownerId": editor.id}
    first = (
        await client.post("/api/agents/previews/draft", json={"draft": draft, "body": "Hello"})
    ).json()
    old = await Conversation.get_or_none(druks_db, first["id"])
    message = await old.get_unanswered_message(druks_db)
    assert await message.mark_delivered(druks_db)
    await druks_db.commit()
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
        scoped_to=old.sandbox_scope,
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
                "/api/agents/previews/draft",
                json={"draft": {**draft, "model": "model-being-edited"}, "startOver": True},
            )
        ).json()
        assert fresh["id"] != old.id
        assert fresh["messages"] == []
        assert fresh["costUsd"] == 0
        conversation = await Conversation.get_or_none(druks_db, fresh["id"])
        assert conversation.sandbox_scope == old.sandbox_scope
        release.assert_not_awaited()
    else:
        assert (await client.delete("/api/agents/previews/draft")).status_code == 204
        assert (await client.get("/api/agents/previews/draft")).json() is None
        release.assert_awaited_once_with(host_id="test-host")
    for run in runs:
        await druks_db.refresh(run)
    assert [run.state for run in runs] == ["cancelled", "cancelled", "cancelled", "finished"]
    assert not runs[1].input_gate
    assert (
        await druks_db.scalar(
            select(func.count())
            .select_from(Event)
            .where(
                Event.type == "workflow.cancelled",
                Event.payload["run"].as_string().in_([run.id for run in runs]),
            )
        )
        == 3
    )
    assert (await client.get(f"/api/chat/conversations/{old.id}")).json()["deletedAt"]
    assert await druks_db.scalar(
        select(workflow_status.c.workflow_uuid).where(
            workflow_status.c.workflow_uuid == f"{CANCEL_TURNS_WORKFLOW}:{old.id}"
        )
    )
    request = AsyncMock()
    monkeypatch.setattr(Bridge, "request", request)
    monkeypatch.setattr(
        service, "get_running_sandbox", AsyncMock(return_value=SimpleNamespace(aclose=AsyncMock()))
    )
    monkeypatch.setattr(service, "step_session", session_scope)
    await inspect.unwrap(service.cancel_turns)(old.id)
    request.assert_awaited_once_with("cancel", conversationId=old.id, messageId=message.id)
    await druks_db.refresh(message)
    assert message.state == MessageState.CANCELLED
    with pytest.raises(FatalError, match=r"^The conversation was deleted\.$"):
        await run_workflow(
            RunInstruction,
            account_id=editor.id,
            instruction="Continue the test task.",
            **{_CONVERSATION_INPUT_KEY: old.id},
        )


async def test_preview_cost_and_work_stay_out_of_agent_reads(druks_db, editor, client, monkeypatch):
    agent = (await client.post("/api/agents", json=AGENT)).json()
    draft = {**AGENT, "ownerId": editor.id}
    preview = (
        await client.post(
            f"/api/agents/previews/{agent['id']}",
            json={"draft": draft, "agentId": agent["id"], "body": "Test"},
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
        "cost": 0,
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
    for state in ("running", "parked", "failed"):
        run = await seed_note_run(
            druks_db,
            account_id=editor.id,
            state=state,
            input_gate="approve" if state == "parked" else None,
            input_request={"presentation": "in_app", "label": "Approve?"}
            if state == "parked"
            else None,
        )
        run.conversation_id = conversation.id
        (await seed_call(druks_db, run, "summarize")).cost_usd = 8
    await druks_db.commit()
    monkeypatch.setattr(DBOS, "list_schedules_async", AsyncMock(return_value=[]))
    assert (await client.get(f"/api/chat/conversations/{conversation.id}")).json()["costUsd"] == 3.5
    detail = (await client.get(f"/api/agents/{agent['id']}")).json()
    assert detail["activity"] == {"runs": 0, "people": 0, "lastAskAt": None, "costUsd": 0}
    assert (await client.get(f"/api/agents/{agent['id']}/runs")).json()["runs"] == []
    assert (await client.get(f"/api/agents/{agent['id']}/waiting")).json() == []
    usage = (await client.get(f"/api/agents/{agent['id']}/usage")).json()
    assert usage["conversations"] == []
    assert usage["runs"] == {"running": 0, "waiting": 0, "waitingForYou": 0}
    dashboard = (await client.get("/api/dashboard/overview")).json()
    assert [dashboard[name]["total"] for name in ("needsYou", "running", "failed")] == [1, 1, 1]
    assert await Agent.list_costs(
        druks_db, [agent["id"]], kinds=[Summarize.kind], since=Base.utc_now() - timedelta(days=7)
    ) == {agent["id"]: 0}
    assert len(await Run.list_active_for_conversation(druks_db, conversation.id)) == 2
    assert await service.report_result(druks_db, run, result="The task finished") == conversation.id


async def test_four_tools_are_hidden_and_refused_for_a_preview(tmp_path, druks_db, editor, client):
    preview = (
        await client.post(
            "/api/agents/previews/draft", json={"draft": {**AGENT, "ownerId": editor.id}}
        )
    ).json()
    _, token = await PersonalAccessToken.create(druks_db, account_id=editor.id, name="try it")
    await druks_db.commit()
    headers = {CONVERSATION_HEADER: preview["id"]}
    tools = {
        "create_schedule": (
            "POST",
            "/api/schedules",
            {"tool": "chat_run_instruction", "arguments": {}, "cron": "0 9 * * *"},
        ),
        "change_schedule": (
            "PUT",
            "/api/schedules/missing",
            {
                "tool": "chat_run_instruction",
                "arguments": {},
                "cron": "0 9 * * *",
                "schedule_id": "missing",
            },
        ),
        "chat_create_reminder": (
            "POST",
            "/api/chat/reminders",
            {"body": "Hello", "delay_seconds": 5},
        ),
        "chat_start_conversation": (
            "POST",
            "/api/chat/connection/conversations",
            {"phone": "+41700000001", "name": "Ana"},
        ),
    }
    for method, url, body in tools.values():
        refused = await client.request(method, url, json=body, headers=headers)
        assert refused.status_code == 404
        assert refused.json()["code"] == "TOOL_NOT_AVAILABLE"
    app = configure_app_for_test(settings=make_settings(tmp_path), authenticated=False)
    async with live(app), _client(app, token, headers=headers) as mcp:
        names = {tool.name for tool in await mcp.list_tools()}
        assert set(tools).isdisjoint(names)
        assert "chat_run_instruction" in names
        for name, (_, _, body) in tools.items():
            assert (await mcp.call_tool(name, body, raise_on_error=False)).is_error
    async with live(app), _client(app, token) as mcp:
        assert set(tools).issubset({tool.name for tool in await mcp.list_tools()})
    assert await Reminder.list_for_account(druks_db, editor.id) == []
