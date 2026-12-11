from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import IDENTITY_HEADER, header_client, seed_note_run
from dbos import DBOS
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.constants import CONVERSATION_HEADER
from druks.chat.enums import ConversationKind, ConversationSource, MessageRole
from druks.chat.models import Conversation, Message
from druks.schedules.constants import SCHEDULE_HEADER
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


async def test_waiting_matches_the_dashboard_beyond_recent_runs(
    tmp_path: Path, druks_db, page_agent
):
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
        overview = client.get("/api/dashboard/overview", headers=headers).json()
        waiting = client.get(f"/api/agents/{agent.id}/waiting", headers=headers).json()
        recent = client.get(f"/api/agents/{agent.id}/runs", headers=headers).json()["runs"]
    assert {row["id"] for row in waiting} == expected
    assert all(row["inputRequest"]["label"] == "Approve?" for row in waiting)
    assert {row["run"] for row in overview["needsYou"]["rows"]} == expected
    assert not expected.intersection(row["id"] for row in recent)
    assert len(recent) == 5


async def test_runs_page_by_start_and_id_and_read_tasks_and_rooms_in_groups(
    tmp_path: Path, druks_db, page_agent, monkeypatch
):
    agent, owner = page_agent
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Private title", agent_id=agent.id
    )
    conversation.source = ConversationSource.SLACK
    conversation.thread_id = "C1:123"
    message = await druks_db.scalar(
        select(Message).where(Message.conversation_id == conversation.id)
    )
    message.transcript = "Spoken title"
    rooms = AsyncMock(return_value={"C1": "security"})
    monkeypatch.setattr(SlackChannel, "list_channel_names", rooms)
    runs = []
    for _ in range(3):
        run = await seed_run(druks_db, kind="chat.run_task", account_id=owner.id, state="finished")
        run.conversation_id = conversation.id
        run.created_at = datetime(2026, 1, 1, tzinfo=UTC)
        runs.append(run)
    runs[-1].schedule_id = "stopped-schedule"
    inputs = AsyncMock(
        side_effect=lambda **query: [
            SimpleNamespace(
                workflow_id=run_id, input={"args": [None, {"task": f"Review {run_id}"}]}
            )
            for run_id in query["workflow_ids"]
        ]
    )
    monkeypatch.setattr(DBOS, "list_workflows_async", inputs)
    await druks_db.flush()
    headers = {IDENTITY_HEADER: owner.username}
    url = f"/api/agents/{agent.id}/runs"
    with header_client(tmp_path) as client:
        first = client.get(url, params={"limit": 1}, headers=headers)
        older = client.get(
            url, params={"before": first.json()["nextCursor"], "limit": 2}, headers=headers
        )
        oldest = client.get(url, params={"before": older.json()["nextCursor"]}, headers=headers)
        full_page = client.get(url, params={"limit": 4}, headers=headers)
    ask, *rows = first.json()["runs"] + older.json()["runs"] + oldest.json()["runs"]
    assert (
        ask["type"],
        ask["body"],
        ask["transcript"],
        ask["file"],
        ask["state"],
        ask["source"],
        ask["room"],
    ) == (
        "ask",
        "Private title",
        "Spoken title",
        None,
        "pending",
        "slack",
        "#security",
    )
    assert [row["id"] for row in rows] == [run.id for run in reversed(runs)]
    assert rows[0]["task"] == f"Review {runs[-1].id}"
    assert (rows[0]["source"], rows[0]["room"], rows[0]["scheduleId"]) == (
        "slack",
        "#security",
        "stopped-schedule",
    )
    assert not oldest.json()["nextCursor"]
    assert len(full_page.json()["runs"]) == 4
    assert not full_page.json()["nextCursor"]


@pytest.mark.parametrize(
    ("is_private", "viewer_name"), [(False, "member"), (True, "member"), (True, "admin")]
)
async def test_agent_reads_show_asks_and_keep_replies_and_schedule_arguments_private(
    tmp_path: Path, druks_db, page_agent, monkeypatch, is_private: bool, viewer_name: str
):
    agent, owner = page_agent
    owner.role = "member"
    agent.is_private = is_private
    member = await Account.get_or_create(druks_db, "member@example.com")
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    admin.role = "admin"
    viewer = {"member": member, "admin": admin}[viewer_name]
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
        cron="0 9 * * 1",
        tool_names=["chat_run_task"],
    )
    run = await seed_run(druks_db, kind="chat.run_task", account_id=owner.id, state="finished")
    run.conversation_id = conversation.id
    run.schedule_id = schedule.id
    inputs = AsyncMock(
        return_value=[
            SimpleNamespace(workflow_id=run.id, input={"args": [None, {"task": "Private task"}]})
        ]
    )
    monkeypatch.setattr(DBOS, "list_workflows_async", inputs)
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
            for part in ("", "/runs", "/schedules", "/waiting")
        ]
    expected_status = 404 if is_private and viewer_name == "member" else 200
    assert [response.status_code for response in responses] == [expected_status] * 4
    if expected_status == 200:
        for response in responses:
            assert "Private reply" not in response.text
            assert "Private argument" not in response.text
            assert conversation.id not in response.text
        assert [response for response in responses if "Private title" in response.text] == [
            responses[1]
        ]
        assert [row.get("task") or row.get("body") for row in responses[1].json()["runs"]] == [
            "Private task",
            "Private title",
        ]
        assert responses[2].json()[0]["task"] == "Private task"
        assert not responses[2].json()[0]["isEnabled"]
        assert not responses[2].json()[0]["nextRunAt"]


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


async def test_schedule_header_is_bound_to_its_account_and_conversation(
    tmp_path: Path, druks_db, page_agent
):
    agent, owner = page_agent
    conversation = await Conversation.create(
        druks_db, account_id=owner.id, body="Ask", agent_id=agent.id
    )
    other = await Conversation.create(druks_db, account_id=owner.id, body="Other")
    coworker = await Account.get_or_create(druks_db, "coworker@example.com")
    coworkers_chat = await Conversation.create(druks_db, account_id=coworker.id, body="Own chat")
    schedule = await Schedule.create(
        druks_db,
        account=owner,
        conversation_id=conversation.id,
        tool="chat_run_task",
        arguments={"task": "Review"},
        cron="0 9 * * *",
        tool_names=["chat_run_task"],
    )
    await druks_db.flush()
    headers = {IDENTITY_HEADER: owner.username, SCHEDULE_HEADER: schedule.id}
    with header_client(tmp_path) as client:
        refused = client.post(
            "/api/chat/tasks",
            json={"task": "Review"},
            headers={**headers, CONVERSATION_HEADER: other.id},
        )
        foreign = client.post(
            "/api/chat/tasks",
            json={"task": "Review"},
            headers={
                IDENTITY_HEADER: coworker.username,
                SCHEDULE_HEADER: schedule.id,
                CONVERSATION_HEADER: coworkers_chat.id,
            },
        )
    assert (refused.status_code, foreign.status_code) == (403, 403)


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
        tool="chat_run_task",
        arguments={"note": "Not a task"},
        cron="0 9 * * *",
        tool_names=["chat_run_task"],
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
    assert row["source"] == "slack"
    assert row["room"] == ("#security" if is_room else None)
    assert not row["task"]
    assert "Private DM" not in response.text
    assert "Not a task" not in response.text
