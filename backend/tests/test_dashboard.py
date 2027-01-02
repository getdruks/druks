import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from druks.accounts.models import Account
from druks.api import dashboard
from druks.apps import loader
from druks.catalog import Catalog
from druks.chat.channels.slack.channel import SlackChannel
from druks.chat.models import Conversation, Reminder
from druks.durable.constants import EARLIER_RUN_EVENT
from druks.durable.dbos_state import workflow_events, workflow_status
from druks.schedules.models import Schedule
from druks.teams.models import Team
from druks.testing import configure_app_for_test, make_settings, seed_run
from druks.user_settings.models import SettingsOverride
from druks_field_notes.workflows import Summarize, Survey
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, druks_db):
    app = configure_app_for_test(settings=make_settings(tmp_path))
    with TestClient(app) as client:
        yield client


async def test_schedules_resolve_paused_override_and_operator_timezone(
    client, druks_db, monkeypatch
):
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    await SettingsOverride.set_workflow_setting(druks_db, Summarize.kind, "schedule", "15 10 * * 1")
    await SettingsOverride.set_workflow_setting(druks_db, Summarize.kind, "schedule_enabled", False)
    settings = dashboard.get_settings().model_copy(update={"timezone": "Europe/Madrid"})
    monkeypatch.setattr(dashboard, "get_settings", lambda: settings)

    response = client.get("/api/dashboard/schedules")

    assert response.status_code == 200
    assert {
        "app": "field_notes",
        "kind": Summarize.kind,
        "cron": "15 10 * * 1",
        "defaultCron": "0 9 * * *",
        "enabled": False,
        "timezone": "Europe/Madrid",
        "nextRunAt": None,
        "runs": [],
    } in response.json()["rows"]


def test_dashboard_requires_the_existing_identity_gate(tmp_path, druks_db):
    app = configure_app_for_test(
        settings=make_settings(tmp_path, identity={"mode": "header", "header": "X-Edge-Email"}),
        authenticated=False,
    )
    with TestClient(app) as anonymous:
        assert anonymous.get("/api/inbox/needs-you").status_code == 401
        assert anonymous.get("/api/inbox/waiting").status_code == 401
        assert anonymous.get("/api/dashboard/schedules").status_code == 401
        assert (
            anonymous.post("/api/dashboard/schedules/field_notes.summarize/run").status_code == 401
        )


async def test_schedule_history_is_bounded_and_excludes_downstream_runs(
    client, druks_db, monkeypatch
):
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    timestamp = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000)
    for index in range(12):
        await druks_db.execute(
            workflow_status.insert().values(
                workflow_uuid=f"invocation-{index}",
                schedule_name=Summarize.kind,
                status="ERROR" if index == 11 else "SUCCESS",
                created_at=timestamp + index * 60_000,
                started_at_epoch_ms=timestamp + index * 60_000 + 1_000,
                completed_at=timestamp + index * 60_000 + 39_000,
            )
        )
    await druks_db.execute(
        workflow_status.insert().values(
            workflow_uuid="downstream", status="PENDING", created_at=timestamp
        )
    )

    response = client.get("/api/dashboard/schedules")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    row = next(row for row in response.json()["rows"] if row["kind"] == Summarize.kind)
    assert [run["run"] for run in row["runs"]] == [
        f"invocation-{index}" for index in range(11, 3, -1)
    ]
    assert row["runs"][0] == {
        "run": "invocation-11",
        "status": "ERROR",
        "createdAt": "2026-01-01T00:11:00Z",
        "startedAt": "2026-01-01T00:11:01Z",
        "finishedAt": "2026-01-01T00:11:39Z",
        "rows": None,
        "earlierRun": None,
    }


async def test_schedule_history_gives_what_each_finished_tick_did_with_each_row(
    client, druks_db, monkeypatch
):
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    timestamp = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000)
    ticks = {
        "older": {
            "started": [{"id": 1, "key": "getdruks/a", "run": "run-a"}],
            "empty_needs": [{"id": 2, "key": "getdruks/b", "needs": ["profile"]}],
            "up_to_date": [],
        },
        "failed": None,
        "newest": {
            "started": [],
            "empty_needs": [
                {"id": 1, "key": "getdruks/a", "needs": ["profile"]},
                {"id": 2, "key": "getdruks/b", "needs": ["profile", "market.name"]},
            ],
            "up_to_date": [{"id": 3, "key": "acme/site", "version": "a1b2c3"}],
        },
    }
    for index, (name, result) in enumerate(ticks.items()):
        await druks_db.execute(
            workflow_status.insert().values(
                workflow_uuid=name,
                schedule_name=Summarize.kind,
                status="SUCCESS" if result else "ERROR",
                created_at=timestamp + index * 60_000,
            )
        )
        if result:
            await druks_db.execute(
                workflow_events.insert().values(
                    workflow_uuid=name,
                    key="rows",
                    value=json.dumps(result),
                    serialization="portable_json",
                )
            )

    response = client.get("/api/dashboard/schedules")

    row = next(row for row in response.json()["rows"] if row["kind"] == Summarize.kind)
    assert [(run["run"], run["rows"]) for run in row["runs"]] == [
        (
            "newest",
            {
                "started": [],
                "emptyNeeds": [
                    {"id": 1, "key": "getdruks/a", "needs": ["profile"]},
                    {"id": 2, "key": "getdruks/b", "needs": ["profile", "market.name"]},
                ],
                "upToDate": [{"id": 3, "key": "acme/site"}],
            },
        ),
        ("failed", None),
        (
            "older",
            {
                "started": [{"id": 1, "key": "getdruks/a"}],
                "emptyNeeds": [{"id": 2, "key": "getdruks/b", "needs": ["profile"]}],
                "upToDate": [],
            },
        ),
    ]


async def test_schedule_history_gives_why_a_tick_started_nothing_and_the_earlier_run(
    client, druks_db, monkeypatch
):
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    await druks_db.execute(
        workflow_status.insert().values(
            workflow_uuid="tick",
            schedule_name=Summarize.kind,
            status="SUCCESS",
            created_at=int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000),
        )
    )
    await druks_db.execute(
        workflow_events.insert().values(
            workflow_uuid="tick",
            key=EARLIER_RUN_EVENT,
            value=json.dumps("earlier"),
            serialization="portable_json",
        )
    )

    response = client.get("/api/dashboard/schedules")

    row = next(row for row in response.json()["rows"] if row["kind"] == Summarize.kind)
    assert [(run["run"], run["earlierRun"]) for run in row["runs"]] == [("tick", "earlier")]


async def test_next_invocation_uses_installation_wall_clock(client, monkeypatch):
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    settings = dashboard.get_settings().model_copy(update={"timezone": "Europe/Madrid"})
    monkeypatch.setattr(dashboard, "get_settings", lambda: settings)
    now = datetime.now(UTC)

    response = client.get("/api/dashboard/schedules")

    row = next(row for row in response.json()["rows"] if row["kind"] == Summarize.kind)
    next_run = datetime.fromisoformat(row["nextRunAt"]).astimezone(ZoneInfo("Europe/Madrid"))
    assert next_run.hour == 9
    assert next_run.minute == 0
    assert now < next_run < now + timedelta(hours=26)


@pytest.mark.parametrize("cron", ["0 0 31 2 *", "*/10 * * * * *"])
async def test_schedule_with_no_future_date_or_seconds(client, monkeypatch, cron):
    monkeypatch.setattr(Summarize, "every", cron)

    response = client.get("/api/dashboard/schedules")

    assert response.status_code == 200
    row = next(row for row in response.json()["rows"] if row["kind"] == Summarize.kind)
    if cron == "0 0 31 2 *":
        assert row["nextRunAt"] is None
    else:
        assert datetime.fromisoformat(row["nextRunAt"]).second % 10 == 0


async def test_run_now_triggers_a_paused_schedule_without_changing_overrides(
    client, druks_db, monkeypatch
):
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    # The tick of a workflow with no dispatch() is the run itself.
    monkeypatch.setattr(Summarize, "dispatch", None)
    await SettingsOverride.set_workflow_setting(druks_db, Summarize.kind, "schedule_enabled", False)
    monkeypatch.setattr(
        "druks.durable.engine.get_schedule", AsyncMock(return_value={"status": "PAUSED"})
    )
    trigger = Mock(return_value=Mock(get_workflow_id=Mock(return_value="scheduled-invocation")))
    # web runs no DBOS, so the client queues the tick.
    monkeypatch.setattr(
        "druks.durable.engine.get_dbos_client", lambda: Mock(trigger_schedule=trigger)
    )

    response = client.post(f"/api/dashboard/schedules/{Summarize.kind}/run")

    assert response.status_code == 202
    assert response.json() == {"run": "scheduled-invocation"}
    trigger.assert_called_once_with(Summarize.kind)
    workflow = (await Catalog.current(druks_db)).workflows[Summarize.kind]
    assert not await workflow.has_enabled_schedule(druks_db)


async def test_run_now_names_no_run_for_a_workflow_with_dispatch(client, monkeypatch):
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    monkeypatch.setattr(
        "druks.durable.engine.get_schedule", AsyncMock(return_value={"status": "ACTIVE"})
    )
    trigger = Mock(return_value=Mock(get_workflow_id=Mock(return_value="tick")))
    # web runs no DBOS, so the client queues the tick.
    monkeypatch.setattr(
        "druks.durable.engine.get_dbos_client", lambda: Mock(trigger_schedule=trigger)
    )

    response = client.post(f"/api/dashboard/schedules/{Summarize.kind}/run")

    assert response.status_code == 202
    # The tick only calls dispatch(), so it has no Run row for a link to open.
    assert response.json() == {"run": None}
    trigger.assert_called_once_with(Summarize.kind)


NIGHTLY_SWEEP = """
apiVersion: druks/v1
kind: Workflow
name: nightly-sweep-repos
steps:
  - {name: sweep, run: "true"}
runs:
  onSchedule: "0 9 * * *"
"""


@pytest.mark.parametrize(
    ("overlap", "run"),
    [("  overlap: false\n", None), ("", "tick")],
    ids=["overlap-false", "no-overlap"],
)
async def test_run_now_names_no_run_only_for_a_workflow_file_with_overlap_false(
    client, manifests, monkeypatch, overlap, run
):
    (manifests / "nightly-sweep-repos.yaml").write_text(NIGHTLY_SWEEP + overlap)
    loader.load_installed_apps()
    monkeypatch.setattr(
        "druks.durable.engine.get_schedule", AsyncMock(return_value={"status": "ACTIVE"})
    )
    trigger = Mock(return_value=Mock(get_workflow_id=Mock(return_value="tick")))
    monkeypatch.setattr(
        "druks.durable.engine.get_dbos_client", lambda: Mock(trigger_schedule=trigger)
    )

    response = client.post("/api/dashboard/schedules/nightly-sweep-repos/run")

    # With 'overlap: false' the tick can meet an earlier run and start nothing. It then has
    # no run for a link to open. With no 'overlap', a start by a person always makes a run.
    assert response.json() == {"run": run}


async def test_run_now_rejects_unknown_unscheduled_and_unavailable_workflows(client, monkeypatch):
    assert client.post("/api/dashboard/schedules/missing/run").status_code == 404
    monkeypatch.setattr(Summarize, "every", None)
    assert client.post(f"/api/dashboard/schedules/{Summarize.kind}/run").status_code == 404
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    monkeypatch.setattr("druks.durable.engine.get_schedule", AsyncMock(return_value=None))
    assert client.post(f"/api/dashboard/schedules/{Summarize.kind}/run").status_code == 503


async def test_run_now_refuses_a_member_outside_the_apps_team(client, druks_db, monkeypatch):
    await Account.get_or_create(druks_db, "admin@example.com")
    await Account.get_or_create(druks_db, "op@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")

    response = client.post(f"/api/dashboard/schedules/{Summarize.kind}/run")

    assert response.status_code == 403


async def test_a_member_outside_the_apps_team_sees_none_of_its_work(client, druks_db, monkeypatch):
    await Account.get_or_create(druks_db, "admin@example.com")
    await Account.get_or_create(druks_db, "op@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    await seed_run(
        druks_db,
        kind=Survey.kind,
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app"},
    )
    schedules = client.get("/api/dashboard/schedules").json()["rows"]
    assert Summarize.kind not in {schedule["kind"] for schedule in schedules}
    assert client.get("/api/inbox/needs-you").json() == []
    assert client.get("/api/inbox/waiting").json() == {"total": 0, "byPage": {}, "byApp": {}}


async def test_the_schedules_hold_the_agent_schedules_and_the_reminders_of_the_caller(
    client, druks_db, monkeypatch
):
    account = await Account.get_or_create(druks_db, "op@example.com")
    other = await Account.get_or_create(druks_db, "another@example.invalid")
    schedules = []
    for owner in (account, other):
        chat = await Conversation.create(druks_db, account_id=owner.id, body="Read the news")
        schedules.append(
            await Schedule.create(
                druks_db,
                account=owner,
                agent_id=chat.agent_id,
                conversation_id=chat.id,
                tool="removed_app_scan",
                arguments={"repo": "acme/api"},
                cron="0 8 * * 1-5",
                tool_names=["removed_app_scan"],
            )
        )
        Reminder.create(druks_db, chat, owner, body="Call Fabrikam", cron="30 8 * * *")
    monkeypatch.setattr(
        "druks.durable.engine.list_schedules",
        AsyncMock(return_value=[{"schedule_name": schedules[0].schedule_name, "status": "PAUSED"}]),
    )
    await druks_db.flush()

    answer = client.get("/api/dashboard/schedules").json()

    [schedule] = answer["schedules"]
    assert (schedule["id"], schedule["cron"], schedule["isEnabled"], schedule["nextRunAt"]) == (
        schedules[0].id,
        "0 8 * * 1-5",
        False,
        None,
    )
    # The owner can still delete a schedule whose tool is deleted.
    assert (schedule["tool"], schedule["fields"]) == ("removed_app_scan", [])
    [reminder] = answer["reminders"]
    assert (reminder["body"], reminder["cron"]) == ("Call Fabrikam", "30 8 * * *")


async def test_the_dashboard_names_the_room_of_a_schedule_without_a_chat(
    client, druks_db, monkeypatch
):
    owner = await Account.get_or_create(druks_db, "op@example.com")
    await Schedule.create(
        druks_db,
        account=owner,
        agent_id=None,
        source="slack",
        room_id="C1",
        tool="list_schedules",
        arguments={},
        cron="0 9 * * *",
        tool_names=["list_schedules"],
    )
    monkeypatch.setattr("druks.durable.engine.list_schedules", AsyncMock(return_value=[]))
    monkeypatch.setattr(SlackChannel, "list_channel_names", AsyncMock(return_value={"C1": "eng"}))

    [schedule] = client.get("/api/dashboard/schedules").json()["schedules"]

    assert (schedule["agent"], schedule["conversationId"]) == (None, None)
    assert (schedule["channel"], schedule["room"]) == ("Slack", "#eng")


async def test_an_agent_schedule_gives_the_newest_result_of_each_item_not_its_due_time(
    client, druks_db, monkeypatch
):
    account = await Account.get_or_create(druks_db, "op@example.com")
    chat = await Conversation.create(druks_db, account_id=account.id, body="Review")
    items = [{"item": "acme/api"}, {"item": "acme/web"}]
    schedule = await Schedule.create(
        druks_db,
        account=account,
        agent_id=chat.agent_id,
        conversation_id=chat.id,
        tool="chat_run_task",
        tool_names=["chat_run_task"],
        arguments={"task": "Review"},
        for_each=items,
        cron="0 9 * * *",
    )
    await druks_db.execute(
        workflow_status.insert().values(
            workflow_uuid="tick",
            schedule_name=schedule.schedule_name,
            status="SUCCESS",
            created_at=int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000),
        )
    )
    run = await seed_run(
        druks_db,
        kind="chat.run_task",
        account_id=account.id,
        state="failed",
        failure="The model is down.",
    )
    run.schedule_id = schedule.id
    run.conversation_id = chat.id
    run.schedule_item = items[0]
    monkeypatch.setattr("druks.durable.engine.list_schedules", AsyncMock(return_value=[]))
    await druks_db.flush()

    [shown] = client.get("/api/dashboard/schedules").json()["schedules"]

    failed, waiting = shown["results"]
    assert (failed["runId"], failed["state"], failed["text"]) == (
        run.id,
        "failed",
        "The model is down.",
    )
    assert waiting is None


@pytest.mark.parametrize(
    ("status", "has_older_run", "state"),
    [("SUCCESS", False, "finished"), ("ERROR", True, "failed"), ("SUCCESS", True, "parked")],
)
async def test_an_agent_schedule_gives_the_outcome_of_a_due_time_that_left_no_result(
    client, druks_db, monkeypatch, status, has_older_run, state
):
    account = await Account.get_or_create(druks_db, "op@example.com")
    chat = await Conversation.create(druks_db, account_id=account.id, body="Review")
    schedule = await Schedule.create(
        druks_db,
        account=account,
        agent_id=chat.agent_id,
        conversation_id=chat.id,
        tool="chat_run_task",
        tool_names=["chat_run_task"],
        arguments={"task": "Review"},
        cron="0 9 * * *",
    )
    due_at = datetime(2026, 1, 2, tzinfo=UTC)
    await druks_db.execute(
        workflow_status.insert().values(
            workflow_uuid="tick",
            schedule_name=schedule.schedule_name,
            status=status,
            created_at=int(due_at.timestamp() * 1000),
        )
    )
    if has_older_run:
        run = await seed_run(
            druks_db,
            kind="chat.run_task",
            account_id=account.id,
            state="parked",
            input_gate="approve",
        )
        run.schedule_id = schedule.id
        run.conversation_id = chat.id
        run.created_at = due_at - timedelta(days=1)
    monkeypatch.setattr("druks.durable.engine.list_schedules", AsyncMock(return_value=[]))
    await druks_db.flush()

    [shown] = client.get("/api/dashboard/schedules").json()["schedules"]

    [result] = shown["results"]
    assert result["state"] == state
