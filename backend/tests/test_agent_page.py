import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import IDENTITY_HEADER, header_client, seed_note_run
from dbos import DBOS
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.enums import ConversationKind, ConversationSource, MessageRole
from druks.chat.models import Conversation, Message
from druks.durable.dbos_state import workflow_events, workflow_status
from druks.durable.models import Run
from druks.schedules.constants import SKIPPED_CALLS_EVENT
from druks.schedules.models import Schedule
from druks.services.exceptions import ServiceNotConnectedError
from druks.teams.models import Team
from druks.testing import seed_run
from sqlalchemy import select


@pytest.fixture
async def page_agent(druks_db):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    agent = Agent(
        name="Security engineer",
        slug="security-engineer",
        description="Reviews code",
        instructions="Read the diff.",
        skills=[],
        services=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        owner_id=owner.id,
        is_private=False,
    )
    druks_db.add(agent)
    await druks_db.flush()
    return agent, owner


async def test_waiting_matches_the_inbox(tmp_path: Path, druks_db, page_agent):
    agent, default = page_agent
    viewer = await Account.get_or_create(druks_db, "viewer@example.com")
    other = await Account.get_or_create(druks_db, "other@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[viewer.id], apps=["field_notes"])
    conversation = await Conversation.create(
        druks_db, account_id=viewer.id, body="Ask", agent_id=agent.id
    )
    expected = set()
    for index, (owner, approver, state, presentation, needs_viewer) in enumerate(
        [
            (viewer, None, "parked", "in_app", True),
            (other, viewer.username, "parked", "in_app", True),
            (default, None, "parked", "in_app", True),
            (viewer, other.username, "parked", "in_app", False),
            (other, None, "parked", "in_app", False),
            (viewer, None, "finished", "in_app", False),
            (viewer, None, "parked", "", False),
        ]
    ):
        run = await seed_note_run(
            druks_db,
            account_id=owner.id,
            state=state,
            input_gate="approve" if state == "parked" else None,
            input_request={"presentation": presentation, "approver": approver, "label": "Approve?"},
        )
        run.conversation_id = conversation.id
        run.created_at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=index)
        if needs_viewer:
            expected.add(run.id)
    for _ in range(6):
        run = await seed_note_run(druks_db, account_id=viewer.id, state="finished")
        run.conversation_id = conversation.id
    await druks_db.flush()
    headers = {IDENTITY_HEADER: viewer.username}
    with header_client(tmp_path) as client:
        inbox = client.get("/api/inbox/needs-you", headers=headers).json()
        waiting = client.get(f"/api/agents/{agent.id}/waiting", headers=headers).json()
    assert {row["id"] for row in waiting} == expected
    assert all(row["inputRequest"]["label"] == "Approve?" for row in waiting)
    assert {row["run"] for row in inbox} == expected


async def test_a_report_in_a_room_is_a_chat_of_the_agent_only_after_its_person_writes(
    tmp_path: Path, druks_db, page_agent
):
    agent, owner = page_agent
    room = Conversation(
        account_id=owner.id,
        agent_id=agent.id,
        source=ConversationSource.SLACK,
        user_id="U1",
        thread_id="C1",
        kind=ConversationKind.SCHEDULE,
    )
    druks_db.add(room)
    await druks_db.flush()
    await room.create_run_conversation(druks_db, conversation_id="run-1", title="Merges")
    report = await druks_db.get(Conversation, "run-1")
    await report.create_message(druks_db, "Three merges.", role=MessageRole.ASSISTANT)
    headers = {IDENTITY_HEADER: owner.username}
    address = f"/api/agents/{agent.id}"

    with header_client(tmp_path) as client:
        chats = client.get(f"{address}/conversations", headers=headers).json()
        usage = client.get(f"{address}/usage", headers=headers).json()
        await report.create_message(druks_db, "Who merged them?")
        written_chats = client.get(f"{address}/conversations", headers=headers).json()
        written_usage = client.get(f"{address}/usage", headers=headers).json()

    # The room itself is one conversation of the agent.
    assert (chats, len(usage["conversations"])) == ([], 1)
    assert [chat["id"] for chat in written_chats] == [report.id]
    assert len(written_usage["conversations"]) == 2


async def test_each_item_of_a_schedule_shows_its_latest_result_and_pages_its_runs(
    tmp_path, druks_db, page_agent, monkeypatch
):
    agent, owner = page_agent
    chat = await Conversation.create(
        druks_db, account_id=owner.id, body="Review", agent_id=agent.id
    )
    items = [{"item": "acme/api"}, {"item": "acme/web"}]
    schedule = await Schedule.create(
        druks_db,
        account=owner,
        conversation_id=chat.id,
        tool="chat_run_task",
        tool_names=["chat_run_task"],
        arguments={"task": "Review"},
        for_each=items,
        cron="0 9 * * *",
    )
    runs = []
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for index in range(7):
        run = await seed_run(druks_db, kind="chat.run_task", account_id=owner.id, state="finished")
        run.schedule_id = schedule.id
        run.conversation_id = chat.id
        run.schedule_item = items[0 if index < 6 else 1]
        run.created_at = start + timedelta(days=index)
        runs.append(run)
    await druks_db.execute(
        workflow_status.insert().values(
            workflow_uuid="tick",
            schedule_name=schedule.schedule_name,
            status="ERROR",
            created_at=int((start + timedelta(days=7)).timestamp() * 1000),
        )
    )
    await druks_db.execute(
        workflow_events.insert().values(
            workflow_uuid="tick",
            key=SKIPPED_CALLS_EVENT,
            serialization="portable_json",
            value=json.dumps([{"item": items[1], "reason": "Access denied."}]),
        )
    )
    await druks_db.flush()
    old = {"answer": "## Ready\nMore"}
    outputs = AsyncMock(
        return_value={runs[5].id: {**old, "summary": "Merged one."}, runs[4].id: old}
    )
    monkeypatch.setattr(Run, "list_outputs", outputs)
    monkeypatch.setattr(DBOS, "list_schedules_async", AsyncMock(return_value=[]))
    headers = {IDENTITY_HEADER: owner.username}
    with header_client(tmp_path) as client:
        [shown] = client.get(f"/api/agents/{agent.id}/schedules", headers=headers).json()
        outputs.assert_awaited_once_with([runs[5].id])
        url = f"/api/schedules/{schedule.id}/runs"
        first = client.get(url, params={"index": 0}, headers=headers).json()
        rest = client.get(
            url, params={"index": 0, "before": first["nextCursor"]}, headers=headers
        ).json()
    ready, refused = shown["results"]
    assert (ready["runId"], ready["text"]) == (runs[5].id, "Merged one.")
    # A run from before the summary shows the first line of its answer.
    assert first["runs"][1]["text"] == "Ready"
    assert (refused["state"], refused["text"]) == ("skipped", "Access denied.")
    assert not refused["runId"]
    assert [row["runId"] for row in first["runs"] + rest["runs"]] == [
        run.id for run in reversed(runs[:6])
    ]
    assert not rest["nextCursor"]


async def test_a_schedule_uses_the_current_chat_or_creates_an_empty_one(
    tmp_path, druks_db, page_agent, monkeypatch
):
    agent, owner = page_agent
    headers = {IDENTITY_HEADER: owner.username}
    monkeypatch.setattr("druks.schedules.service.apply_schedule", AsyncMock())
    request = {"task": "Check releases", "for_each": ["acme/api", "acme/web"], "cron": "0 9 * * *"}
    url = f"/api/agents/{agent.id}"
    with header_client(tmp_path) as client:
        made = client.post(f"{url}/schedules", headers=headers, json=request)
        assert made.status_code == 201
        [chat] = client.get(f"{url}/conversations", headers=headers).json()
        assert chat["isCurrent"] and chat["title"]
        assert not await druks_db.scalar(
            select(Message).where(Message.conversation_id == chat["id"])
        )
        saved = await druks_db.get(Schedule, made.json()["id"])
        assert saved.conversation_id == chat["id"]
        assert saved.for_each == [{"item": "acme/api"}, {"item": "acme/web"}]
        current = await Conversation.create(
            druks_db, account_id=owner.id, agent_id=agent.id, body="Review"
        )
        await current.create_message(
            druks_db,
            "Checking.Ready\nMore",
            role=MessageRole.ASSISTANT,
            tool_calls=[{"textOffset": 9}],
        )
        thread = await Conversation.create(
            druks_db, account_id=owner.id, agent_id=agent.id, body="Ask"
        )
        thread.source = ConversationSource.SLACK
        await druks_db.flush()
        again = client.post(f"{url}/schedules", headers=headers, json=request)
        assert (await druks_db.get(Schedule, again.json()["id"])).conversation_id == current.id
        chats = client.get(f"{url}/conversations", headers=headers).json()
        assert [(row["id"], row["reply"]) for row in chats if row["isCurrent"]] == [
            (current.id, "Ready")
        ]
        assert len(chats) == 3


async def test_agent_reads_keep_other_chats_and_hidden_runs_private(
    tmp_path: Path, druks_db, page_agent, monkeypatch
):
    agent, owner = page_agent
    viewer = await Account.get_or_create(druks_db, "member@example.com")
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Private title", agent_id=agent.id
    )
    await conversation.create_message(druks_db, "Private reply", role=MessageRole.ASSISTANT)
    schedule = await Schedule.create(
        druks_db,
        account=owner,
        conversation_id=conversation.id,
        tool="chat_run_task",
        arguments={"task": "Private task", "secret": "Private argument"},
        for_each=[{"item": "acme/api"}],
        cron="0 9 * * 1",
        tool_names=["chat_run_task"],
    )
    run = await seed_run(druks_db, kind="chat.run_task", account_id=owner.id, state="finished")
    run.conversation_id = conversation.id
    run.schedule_id = schedule.id
    run.schedule_item = schedule.for_each[0]
    monkeypatch.setattr(Run, "_list_owned_kinds", staticmethod(lambda: ["chat.run_task"]))
    monkeypatch.setattr(
        DBOS,
        "list_schedules_async",
        AsyncMock(return_value=[{"schedule_name": schedule.schedule_name, "status": "PAUSED"}]),
    )
    monkeypatch.setattr(
        Agent,
        "get_billing",
        AsyncMock(
            return_value={"method": "api_key", "provider_label": "Anthropic", "account": None}
        ),
    )
    await druks_db.flush()
    with header_client(tmp_path) as client:
        responses = [
            client.get(f"/api/agents/{agent.id}{part}", headers={IDENTITY_HEADER: viewer.username})
            for part in ("", "/conversations", "/schedules", "/waiting")
        ]
    assert [response.status_code for response in responses] == [200] * 4
    for response in responses:
        assert "Private reply" not in response.text
        assert "Private argument" not in response.text
        assert conversation.id not in response.text
    assert responses[1].json() == []
    assert responses[2].json()[0]["forEach"] == [{"item": "acme/api"}]
    assert responses[2].json()[0]["results"] == [None]
    assert responses[2].json()[0]["task"] == "Private task"
    assert not responses[2].json()[0]["isEnabled"]
    assert not responses[2].json()[0]["nextRunAt"]


async def test_only_its_account_sees_a_task_of_a_private_agent(
    tmp_path: Path, druks_db, page_agent, monkeypatch
):
    monkeypatch.setattr(Run, "list_inputs", AsyncMock(return_value={}))
    agent, _ = page_agent
    owner = await Account.get_or_create(druks_db, "asker@example.com")
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    admin.role = "admin"
    agent.owner_id = owner.id
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Check it", agent_id=agent.id
    )
    task = await seed_run(druks_db, kind="chat.run_task", account_id=owner.id, state="finished")
    note_run = await seed_note_run(druks_db, account_id=owner.id, state="finished")
    for run in (task, note_run):
        run.conversation_id = conversation.id

    with header_client(tmp_path) as client:

        async def read_as(account):
            await druks_db.flush()
            return [
                client.get(
                    f"/api/runs/{run.id}", headers={IDENTITY_HEADER: account.username}
                ).status_code
                for run in (task, note_run)
            ]

        assert await read_as(admin) == [200, 200]
        agent.is_private = True
        # Another workflow can concern more people than the chat does.
        assert await read_as(admin) == [404, 200]
        assert await read_as(owner) == [200, 200]


async def test_schedule_switch_admits_its_owner_and_admin_but_not_the_agent_owner(
    tmp_path: Path, druks_db, page_agent, monkeypatch
):
    agent, admin = page_agent
    agent_owner = await Account.get_or_create(druks_db, "agent-owner@example.com")
    setter = await Account.get_or_create(druks_db, "setter@example.com")
    agent.owner_id = agent_owner.id
    conversation = await Conversation.create(
        druks_db, account_id=setter.id, body="Schedule", agent_id=agent.id
    )
    schedule = await Schedule.create(
        druks_db,
        account=setter,
        conversation_id=conversation.id,
        tool="list_schedules",
        arguments={},
        cron="0 9 * * *",
        tool_names=["list_schedules"],
    )
    monkeypatch.setattr(DBOS, "get_schedule_async", AsyncMock(return_value={"status": "ACTIVE"}))
    monkeypatch.setattr(DBOS, "pause_schedule", Mock())
    monkeypatch.setattr(DBOS, "resume_schedule", Mock())
    await druks_db.flush()
    with header_client(tmp_path) as client:
        denied = client.patch(
            f"/api/schedules/{schedule.id}",
            json={"isEnabled": False},
            headers={IDENTITY_HEADER: agent_owner.username},
        )
        paused = client.patch(
            f"/api/schedules/{schedule.id}",
            json={"isEnabled": False},
            headers={IDENTITY_HEADER: setter.username},
        )
        resumed = client.patch(
            f"/api/schedules/{schedule.id}",
            json={"isEnabled": True},
            headers={IDENTITY_HEADER: admin.username},
        )
    assert (denied.status_code, paused.status_code, resumed.status_code) == (403, 200, 200)


@pytest.mark.parametrize("is_room", [False, True])
async def test_schedules_keep_their_source_without_slack_or_a_task(
    tmp_path: Path, druks_db, page_agent, monkeypatch, is_room: bool
):
    agent, owner = page_agent
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Private DM", agent_id=agent.id
    )
    conversation.source = ConversationSource.SLACK
    conversation.kind = ConversationKind.SCHEDULE if is_room else ConversationKind.DEFAULT
    conversation.thread_id = "C1" if is_room else "D1:123"
    if is_room:
        conversation.title = "#security"
    schedule = await Schedule.create(
        druks_db,
        account=owner,
        conversation_id=conversation.id,
        tool="list_schedules",
        arguments={},
        cron="0 9 * * *",
        tool_names=["list_schedules"],
    )
    states = AsyncMock(return_value=[{"schedule_name": schedule.schedule_name, "status": "ACTIVE"}])
    monkeypatch.setattr(DBOS, "list_schedules_async", states)
    monkeypatch.setattr(
        SlackChannel, "list_channel_names", AsyncMock(side_effect=ServiceNotConnectedError("slack"))
    )
    await druks_db.flush()
    with header_client(tmp_path) as client:
        response = client.get(
            f"/api/agents/{agent.id}/schedules", headers={IDENTITY_HEADER: owner.username}
        )
    assert response.status_code == 200
    [row] = response.json()
    assert row["channel"] == "Slack"
    assert row["room"] == ("#security" if is_room else None)
    assert not row["task"]
    assert "Private DM" not in response.text


@pytest.mark.parametrize("kind", ["chat.draft_agent", "chat.improve_instructions"])
async def test_only_its_account_sees_a_run_that_writes_the_text_of_an_agent(druks_db, kind: str):
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    other = await Account.get_or_create(druks_db, "other@example.com")
    run = await seed_run(druks_db, kind=kind, account_id=owner.id, state="finished")

    assert await run.is_hidden_from(other)
    assert not await run.is_hidden_from(owner)
