import inspect
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import IDENTITY_HEADER, header_client, install_service, seed_note_run
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat import service
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.constants import CANCEL_TURNS_WORKFLOW, CONVERSATION_HEADER
from druks.chat.enums import ConversationSource, MessageState
from druks.chat.exceptions import ChatBridgeUnavailable
from druks.chat.models import Conversation, Message, Reminder
from druks.durable.dbos_state import workflow_status
from druks.events.models import Event
from druks.exceptions import ObjectNotFound, PermissionDenied
from druks.files import File
from druks.notifications import constants as notification_constants
from druks.notifications import outbox
from druks.notifications.clicks import take_choice
from druks.notifications.exceptions import AnswerNotAllowedError
from druks.notifications.models import Notification
from druks.notifications.services import get_action_request
from druks.schedules import service as schedule_service
from druks.schedules.models import Schedule
from sqlalchemy import select


@pytest.fixture
async def agent_and_owner(druks_db):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    agent = await Agent.create(
        druks_db,
        owner=owner,
        name="Security engineer",
        description="Reviews code",
        instructions="Read the diff.",
        skills=[],
        services=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        is_private=False,
        channels=[{"source": "slack", "room_id": "C1"}],
    )
    return agent, owner


async def test_delete_keeps_links_and_stops_runs_turns_schedules_and_reports(
    tmp_path: Path, druks_db, agent_and_owner, monkeypatch, direct_steps
):
    agent, owner = agent_and_owner
    coworker = await Account.get_or_create(druks_db, "ana@example.com")
    conversations = [
        await Conversation.create(druks_db, account_id=account.id, body="Review", agent_id=agent.id)
        for account in (owner, coworker)
    ]
    schedules = [
        await Schedule.create(
            druks_db,
            account=account,
            agent_id=agent.id,
            conversation_id=conversation.id,
            tool="chat_run_task",
            arguments={"task": "Review"},
            cron="0 9 * * *",
            tool_names=["chat_run_task"],
        )
        for account, conversation in zip((owner, coworker), conversations, strict=True)
    ]
    messages = list(
        await druks_db.scalars(
            select(Message)
            .where(Message.conversation_id.in_([conversation.id for conversation in conversations]))
            .order_by(Message.created_at, Message.id)
        )
    )
    messages[0].state = MessageState.DELIVERED
    messages.append(
        await conversations[0].create_message(
            druks_db, "Also check the dependencies", state=MessageState.DELIVERED
        )
    )
    runs = []
    for state in ("running", "parked", "scheduled", "finished", "failed"):
        run = await seed_note_run(
            druks_db,
            account_id=owner.id,
            state=state,
            input_gate="approve" if state == "parked" else None,
            input_request={"presentation": "in_app", "label": "Approve?"}
            if state == "parked"
            else None,
        )
        run.conversation_id = conversations[0].id
        run.schedule_id = schedules[0].id
        runs.append(run)
    reminder = Reminder.create(
        druks_db, conversations[0], owner, body="Review now", delay_seconds=1
    )
    reminder.next_send_at = agent.utc_now() - timedelta(seconds=1)
    await druks_db.flush()
    monkeypatch.setattr("druks.durable.engine.delete_schedule", AsyncMock())
    monkeypatch.setattr("druks.durable.engine.list_schedules", AsyncMock(return_value=[]))
    bridge = Mock(request=AsyncMock())
    monkeypatch.setattr(service, "Bridge", Mock(return_value=bridge))
    host = Mock(aclose=AsyncMock())
    monkeypatch.setattr(service, "get_turn_sandbox", AsyncMock(return_value=host))
    headers = {IDENTITY_HEADER: owner.username}
    with header_client(tmp_path) as client:
        uploaded = client.post(
            "/api/apps/core/uploads",
            files={"file": ("notes.txt", b"Private notes", "text/plain")},
            headers=headers,
        ).json()
        messages[0].file = File(id=uploaded["id"])
        await druks_db.flush()
        assert client.get(f"/api/files/{uploaded['id']}", headers=headers).status_code == 200
        usage = client.get(f"/api/agents/{agent.id}/usage", headers=headers)
        assert usage.json()["runs"] == {"running": 1, "waiting": 1, "waitingForYou": 1}
        deleted = client.delete(f"/api/agents/{agent.id}", headers=headers)
        assert deleted.status_code == 204
        assert client.get(f"/api/files/{uploaded['id']}", headers=headers).status_code == 404
        for account, conversation in zip((owner, coworker), conversations, strict=True):
            account_headers = {IDENTITY_HEADER: account.username}
            assert all(
                row["id"] != conversation.id
                for row in client.get(
                    "/api/apps/chat/conversations", headers=account_headers
                ).json()
            )
            assert client.get("/api/schedules", headers=account_headers).json() == []
            detail = client.get(
                f"/api/apps/chat/conversations/{conversation.id}", headers=account_headers
            )
            assert detail.json()["deletedAt"]
            assert (
                client.post(
                    f"/api/apps/chat/conversations/{conversation.id}/messages",
                    json={"body": "Again"},
                    headers=account_headers,
                ).status_code
                == 404
            )
        refused = client.post(f"/api/runs/{runs[-1].id}/retry", headers=headers)
        assert refused.status_code == 409
        assert refused.json() == {
            "code": "CONVERSATION_DELETED",
            "message": "The conversation was deleted. Start a task from another chat.",
            "retryable": False,
        }
        assert client.get(f"/api/runs/{runs[0].id}", headers=headers).status_code == 200
        assert client.get("/api/agents", headers=headers).json() == []
        assert client.get(f"/api/agents/{agent.id}", headers=headers).status_code == 404
        assert (
            client.get(
                "/api/apps/chat/thread",
                headers={**headers, CONVERSATION_HEADER: conversations[0].id},
            ).status_code
            == 404
        )
    await druks_db.refresh(agent)
    assert agent.deleted_at
    assert not agent.channels
    for conversation, schedule in zip(conversations, schedules, strict=True):
        await druks_db.refresh(conversation)
        await druks_db.refresh(schedule)
        assert conversation.agent_id == agent.id
        assert schedule.deleted_at
        assert schedule.conversation_id == conversation.id
    for run in runs:
        await druks_db.refresh(run)
        assert run.conversation_id == conversations[0].id
        assert run.schedule_id == schedules[0].id
    assert [run.state for run in runs] == [
        "cancelled",
        "cancelled",
        "cancelled",
        "finished",
        "failed",
    ]
    for conversation in conversations:
        assert await druks_db.scalar(
            select(workflow_status.c.workflow_uuid).where(
                workflow_status.c.workflow_uuid == f"{CANCEL_TURNS_WORKFLOW}:{conversation.id}"
            )
        )
    bridge.request.assert_not_awaited()
    bridge.request.side_effect = ChatBridgeUnavailable("No answer")
    with pytest.raises(ChatBridgeUnavailable):
        await inspect.unwrap(service.cancel_turns)(conversations[0].id)
    await inspect.unwrap(service.cancel_turns)(conversations[1].id)
    bridge.request.side_effect = None
    bridge.request.reset_mock()
    await inspect.unwrap(service.cancel_turns)(conversations[0].id)
    bridge.request.assert_awaited_once_with(
        "cancel", conversationId=conversations[0].id, messageId=messages[-1].id
    )
    for message in messages:
        await druks_db.refresh(message)
        assert message.state == MessageState.CANCELLED
    assert not await Reminder.list_due(druks_db)
    assert not await Reminder.list_for_account(druks_db, owner.id)
    assert not await service.report_run(druks_db, runs[0], "Cancelled", outcome="cancelled")
    assert len(list(await druks_db.scalars(select(Message)))) == len(messages)
    run_tool = AsyncMock()
    monkeypatch.setattr(schedule_service, "run_tool", run_tool)
    await schedule_service.call_tool(schedules[0].id)
    assert not await schedule_service.report_skip(schedules[0].id, "Skip")
    run_tool.assert_not_awaited()


async def test_delete_stops_a_room_schedule_without_a_chat(druks_db, agent_and_owner, monkeypatch):
    agent, owner = agent_and_owner
    schedule = await Schedule.create(
        druks_db,
        account=owner,
        agent_id=agent.id,
        source="slack",
        room_id="C1",
        tool="chat_run_task",
        arguments={"task": "Review"},
        cron="0 9 * * *",
        tool_names=["chat_run_task"],
    )
    # A run that the schedule started has no conversation until it reports.
    run = await seed_note_run(druks_db, account_id=owner.id)
    run.schedule_id = schedule.id
    await druks_db.flush()
    stop = AsyncMock()
    monkeypatch.setattr("druks.durable.engine.delete_schedule", stop)

    await agent.delete()

    stop.assert_awaited_once_with(schedule.schedule_name)
    assert schedule.deleted_at
    await druks_db.refresh(run)
    assert (run.conversation_id, run.state) == (None, "cancelled")


async def test_delete_cancels_a_run_whose_app_is_no_longer_loaded(druks_db, agent_and_owner):
    agent, owner = agent_and_owner
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Review", agent_id=agent.id
    )
    run = await seed_note_run(druks_db, account_id=owner.id)
    run.conversation_id = conversation.id
    run.kind = "removed_app.review"
    await druks_db.flush()

    await agent.delete()

    await druks_db.refresh(run)
    assert run.state == "cancelled"
    event = await druks_db.scalar(
        select(Event).where(
            Event.type == "workflow.cancelled", Event.payload["run"].as_string() == run.id
        )
    )
    assert event.payload == {
        "run": run.id,
        "kind": "removed_app.review",
        "failure": "The agent was deleted.",
    }
    assert not event.app


async def test_delete_frees_the_name_channel_and_thread_and_removes_all_agent_lookups(
    druks_db, agent_and_owner
):
    agent, owner = agent_and_owner
    connection = await install_service(
        "slack",
        access_token="token",
        identity={"client_id": "c1", "team_id": "T1"},
        secrets={"client_secret": "cs"},
    )
    conversation = await Conversation.get_or_create_for_user(
        druks_db,
        connection,
        owner.id,
        source=ConversationSource.SLACK,
        user_id="U1",
        user_name="Sam",
        user_phone="",
        thread_id="C1:1",
        agent_id=agent.id,
    )
    await conversation.create_message(druks_db, "Review", source_id="slack:1")
    await agent.delete()
    assert not await Agent.get_for_name(druks_db, agent.name)
    assert not await Agent.lookup(druks_db, "Security engineer review this")
    assert not await Agent.get_for_room(druks_db, "C1")
    assert not await Conversation.get_thread_owner(druks_db, connection, thread_id="C1:1")
    assert not await Conversation.list_for_connection(druks_db, connection.id)
    with pytest.raises(ObjectNotFound):
        await Agent.get(druks_db, id=agent.id)
    with pytest.raises(PermissionDenied, match="agent was deleted"):
        await Conversation.get_or_create_for_user(
            druks_db,
            connection,
            owner.id,
            source=ConversationSource.SLACK,
            user_id="U2",
            user_name="Ana",
            user_phone="",
            thread_id="C1:2",
            agent_id=agent.id,
        )
    replacement = await Agent.create(
        druks_db,
        owner=owner,
        name=agent.name.upper(),
        description=agent.description,
        instructions=agent.instructions,
        skills=agent.skills,
        services=agent.services,
        harness=agent.harness,
        model=agent.model,
        is_private=False,
        channels=[{"source": "slack", "room_id": "C1"}],
    )
    assert replacement.id != agent.id
    assert (await Agent.get_for_room(druks_db, "C1")).id == replacement.id


async def test_stop_keeps_the_schedule_and_refuses_change_or_resume(
    tmp_path: Path, druks_db, agent_and_owner, monkeypatch, direct_steps
):
    agent, owner = agent_and_owner
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Review", agent_id=agent.id
    )
    schedule = await Schedule.create(
        druks_db,
        account=owner,
        agent_id=agent.id,
        conversation_id=conversation.id,
        tool="chat_run_task",
        arguments={"task": "Review"},
        cron="0 9 * * *",
        tool_names=["chat_run_task"],
    )
    monkeypatch.setattr("druks.durable.engine.delete_schedule", AsyncMock())
    monkeypatch.setattr("druks.durable.engine.list_schedules", AsyncMock(return_value=[]))
    headers = {IDENTITY_HEADER: owner.username}
    with header_client(tmp_path) as client:
        url = f"/api/schedules/{schedule.id}"
        assert client.delete(url, headers=headers).status_code == 204
        assert (
            client.put(
                url,
                headers=headers,
                json={
                    "tool": schedule.tool,
                    "arguments": schedule.arguments,
                    "for_each": schedule.for_each,
                    "cron": schedule.cron,
                },
            ).status_code
            == 404
        )
        assert client.patch(url, headers=headers, json={"isEnabled": True}).status_code == 404
        assert client.get(f"/api/agents/{agent.id}/schedules", headers=headers).json() == []
    await druks_db.refresh(schedule)
    assert schedule.deleted_at
    assert schedule.conversation_id == conversation.id


async def test_a_deleted_chats_last_turn_keeps_its_cost(druks_db, agent_and_owner):
    agent, owner = agent_and_owner
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Review", agent_id=agent.id
    )
    message = await conversation.get_unanswered_message(druks_db)
    message.state = MessageState.DELIVERED
    await agent.delete()
    await druks_db.commit()
    bridge = Mock(reply=AsyncMock(return_value=("A partial reply", [])))
    await service.finish_turn(
        druks_db,
        conversation,
        message,
        bridge,
        {"status": "cancelled", "harness": "claude", "cost": 0.42, "costBefore": 0, "usage": {}},
    )
    assert message.cost_usd == 0.42
    assert message.state == MessageState.CANCELLED
    assert len(list(await druks_db.scalars(select(Message)))) == 1


async def test_deleted_chats_close_posted_questions_and_status_but_post_nothing_new(
    druks_db, agent_and_owner, monkeypatch, direct_steps
):
    agent, owner = agent_and_owner
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Review", agent_id=agent.id
    )
    conversation.source = ConversationSource.SLACK
    conversation.user_id = "U1"
    run = await seed_note_run(druks_db, account_id=owner.id)
    run.conversation_id = conversation.id
    question = await Notification.create(
        druks_db,
        conversation_id=conversation.id,
        reason="question.asked",
        body="Approve?",
        actions=[{"id": "1", "label": "Approve"}],
    )
    await question.mark_delivered("C1:1")
    status = await Notification.create(
        druks_db,
        conversation_id=conversation.id,
        reason=notification_constants.STATUS_REASON,
        body="Running",
        blocks=[],
        run_id=run.id,
    )
    await status.mark_delivered("C1:2")
    pending = await Notification.create(
        druks_db,
        conversation_id=conversation.id,
        reason="question.asked",
        body="Next?",
        actions=[{"id": "1", "label": "Continue"}],
    )
    remove = AsyncMock()
    show = AsyncMock(return_value="C1:2")
    post = AsyncMock()
    monkeypatch.setattr(SlackChannel, "remove_buttons", remove)
    monkeypatch.setattr(SlackChannel, "show_status", show)
    monkeypatch.setattr(SlackChannel, "post_buttons", post)
    monkeypatch.setattr("druks.durable.engine.get_result", AsyncMock())
    await agent.delete()
    await druks_db.commit()
    assert question.is_acknowledged
    assert (await question.get_account(druks_db)).id == owner.id
    await inspect.unwrap(outbox.close_question)(question.id)
    await outbox.send_status(status.id)
    await inspect.unwrap(outbox.send_notification)(pending.id)
    remove.assert_awaited_once()
    show.assert_awaited_once()
    assert "cancel" in show.call_args.kwargs["body"].lower()
    post.assert_not_awaited()
    with pytest.raises(AnswerNotAllowedError, match="agent was deleted"):
        await take_choice(
            druks_db,
            question.correlation_token,
            "1",
            user="U1",
            account_id=owner.id,
            values={},
            person="Ana",
            escape=str,
        )
    with pytest.raises(AnswerNotAllowedError, match="agent was deleted"):
        await get_action_request(druks_db, status.correlation_token, [0], user_id="U1", values={})
