import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from dbos import DBOS
from druks.accounts.models import Account
from druks.api import dashboard
from druks.apps import loader
from druks.chat.enums import ConversationKind, MessageRole
from druks.chat.models import Conversation, Reminder
from druks.contrib.software_factory.workflows import Build
from druks.durable.dbos_state import workflow_events, workflow_status
from druks.durable.models import Artifact, Run
from druks.events.models import Event
from druks.schedules.models import Schedule
from druks.teams.models import Team
from druks.testing import configure_app_for_test, make_settings, seed_call, seed_run
from druks.user_settings.models import SettingsOverride
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize, Survey
from fastapi.testclient import TestClient
from uuid_utils import uuid7


@pytest.fixture
def client(tmp_path, druks_db):
    app = configure_app_for_test(settings=make_settings(tmp_path))
    with TestClient(app) as client:
        yield client


def overview(client, app=None):
    response = client.get("/api/dashboard/overview", params={"app": app} if app else {})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def waiting(client):
    response = client.get("/api/dashboard/waiting")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json()


async def test_waiting_counts_all_workflows_of_each_app_beyond_the_preview(client, druks_db):
    for kind in [Summarize.kind] * 4 + [Survey.kind, Build.kind, "uninstalled.sweep"]:
        await seed_run(
            druks_db,
            kind=kind,
            state="parked",
            input_gate="review",
            input_request={"presentation": "in_app"},
        )

    assert waiting(client) == {
        "total": 6,
        "byPage": {},
        "byApp": {"field_notes": 5, "software_factory": 1},
    }


async def test_waiting_total_matches_the_dashboard_with_the_callers_chat_questions(
    client, druks_db
):
    await seed_run(
        druks_db,
        kind=Summarize.kind,
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app"},
    )
    for username in ("op@example.com", "other@example.com"):
        owner = await Account.get_or_create(druks_db, username)
        chat = await Conversation.create(druks_db, account_id=owner.id, body="Plan the call")
        await chat.create_message(
            druks_db, "", role=MessageRole.ASSISTANT, question={"question": "When?"}
        )

    body = overview(client)

    total = body["needsYou"]["total"] + len(body["questions"])
    assert total == 2
    assert waiting(client)["total"] == total


async def test_only_the_current_request_for_a_row_counts(client, druks_db):
    note = await Note.create(body="Review the plan")
    await seed_run(
        druks_db,
        kind=Summarize.kind,
        subject=note,
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app"},
    )
    assert waiting(client) == {"total": 1, "byPage": {}, "byApp": {"field_notes": 1}}

    finished_run = await seed_run(druks_db, kind=Summarize.kind, subject=note, state="finished")
    finished_run.created_at = datetime.now(UTC) + timedelta(minutes=1)
    await druks_db.flush()

    assert waiting(client) == {"total": 0, "byPage": {}, "byApp": {}}


async def test_a_workflow_file_counts_only_in_the_total(manifests, client, druks_db):
    (manifests / "check-stock-levels.yaml").write_text(
        "apiVersion: druks/v1\nkind: Workflow\nname: check-stock-levels\n"
        'runs: {onDemand: true}\nsteps: [{name: check, run: "true"}]\n'
    )
    loader.load_installed_apps()
    await seed_run(
        druks_db,
        kind="check-stock-levels",
        state="parked",
        input_gate="review",
        input_request={"presentation": "external"},
    )

    assert waiting(client) == {"total": 1, "byPage": {}, "byApp": {}}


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
        assert anonymous.get("/api/dashboard/waiting").status_code == 401
        assert anonymous.get("/api/dashboard/overview").status_code == 401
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
    monkeypatch.setattr(DBOS, "get_schedule_async", AsyncMock(return_value={"status": "PAUSED"}))
    trigger = Mock(return_value=Mock(get_workflow_id=Mock(return_value="scheduled-invocation")))
    monkeypatch.setattr(DBOS, "trigger_schedule", trigger)

    response = client.post(f"/api/dashboard/schedules/{Summarize.kind}/run")

    assert response.status_code == 202
    assert response.json() == {"run": "scheduled-invocation"}
    trigger.assert_called_once_with(Summarize.kind)
    assert not await Summarize.has_enabled_schedule(druks_db)


async def test_run_now_names_no_run_for_a_workflow_with_dispatch(client, monkeypatch):
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    monkeypatch.setattr(DBOS, "get_schedule_async", AsyncMock(return_value={"status": "ACTIVE"}))
    trigger = Mock(return_value=Mock(get_workflow_id=Mock(return_value="tick")))
    monkeypatch.setattr(DBOS, "trigger_schedule", trigger)

    response = client.post(f"/api/dashboard/schedules/{Summarize.kind}/run")

    assert response.status_code == 202
    # The tick only calls dispatch(), so it has no Run row for a link to open.
    assert response.json() == {"run": None}
    trigger.assert_called_once_with(Summarize.kind)


async def test_run_now_rejects_unknown_unscheduled_and_unavailable_workflows(client, monkeypatch):
    assert client.post("/api/dashboard/schedules/missing/run").status_code == 404
    monkeypatch.setattr(Summarize, "every", None)
    assert client.post(f"/api/dashboard/schedules/{Summarize.kind}/run").status_code == 404
    monkeypatch.setattr(Summarize, "every", "0 9 * * *")
    monkeypatch.setattr(DBOS, "get_schedule_async", AsyncMock(return_value=None))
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
    await seed_run(druks_db, kind=Summarize.kind)
    await seed_run(
        druks_db,
        kind=Survey.kind,
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app"},
    )
    build = await seed_run(druks_db, kind=Build.kind)

    running = overview(client)["running"]
    schedules = client.get("/api/dashboard/schedules").json()["rows"]
    hidden = client.get("/api/dashboard/overview?app=field_notes")

    assert running["total"] == 1
    assert [row["run"] for row in running["rows"]] == [build.id]
    assert Summarize.kind not in {schedule["kind"] for schedule in schedules}
    assert hidden.status_code == 404
    assert waiting(client) == {"total": 0, "byPage": {}, "byApp": {}}


@pytest.mark.parametrize("has_artifact", [True, False])
async def test_artifact_title_comes_from_the_latest_call(client, druks_db, has_artifact):
    note = await Note.create(body="Confirm the delivery date")
    run = await seed_run(
        druks_db,
        kind=Summarize.kind,
        subject=note,
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app", "controls": ["approve"]},
    )
    run.input_requested_at = datetime(2026, 1, 2, tzinfo=UTC)
    first_call = await seed_call(druks_db, run=run, agent="summarize")
    druks_db.add(
        Artifact(
            agent_call_id=first_call.id, kind="markdown", title="Older proposal", path="old.md"
        )
    )
    first_call.created_at = datetime(2026, 1, 1, tzinfo=UTC)
    latest_call = await seed_call(druks_db, run=run, agent="summarize")
    if has_artifact:
        druks_db.add(
            Artifact(
                agent_call_id=latest_call.id,
                kind="markdown",
                title="Reply with the confirmed date",
                path="artifact.md",
            )
        )
    await druks_db.flush()

    response = client.get("/api/dashboard/overview")
    assert response.status_code == 200
    [row] = response.json()["needsYou"]["rows"]
    assert row["requestLabel"] is None
    assert row["artifactTitle"] == ("Reply with the confirmed date" if has_artifact else None)


async def test_exact_totals_keep_old_requests_beyond_two_hundred_runs(client, druks_db):
    request = await seed_run(
        druks_db,
        kind=Summarize.kind,
        state="parked",
        input_gate="review",
        input_request={"presentation": "external", "label": "Confirm delivery"},
    )
    request.input_requested_at = datetime(2026, 1, 1, tzinfo=UTC)
    for _ in range(205):
        await seed_run(druks_db, kind=Summarize.kind)

    body = overview(client)

    assert body["needsYou"]["total"] == 1
    assert body["needsYou"]["rows"][0]["run"] == request.id
    assert body["running"]["total"] == 205
    assert len(body["running"]["rows"]) == 4
    assert body["failed"] == {"total": 0, "rows": []}


@pytest.mark.parametrize(
    "state,section", [("parked", "needsYou"), ("running", "running"), ("failed", "failed")]
)
async def test_previews_have_stable_time_and_id_order(client, druks_db, state, section):
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    runs = []
    for index in range(6):
        run = await seed_run(
            druks_db,
            kind=Summarize.kind,
            state=state,
            input_gate="review" if state == "parked" else None,
            input_request={"presentation": "in_app"} if state == "parked" else None,
        )
        run.created_at = timestamp
        if state == "parked":
            run.input_requested_at = timestamp + timedelta(hours=index // 2)
        await druks_db.execute(
            workflow_status.update()
            .where(workflow_status.c.workflow_uuid == run.id)
            .values(updated_at=int((timestamp + timedelta(hours=index // 2)).timestamp() * 1000))
        )
        runs.append(run.id)
    await druks_db.flush()

    result = overview(client)[section]

    assert result["total"] == 6
    expected = runs if state == "parked" else list(reversed(runs))
    assert [row["run"] for row in result["rows"]] == expected[:4]


async def test_newest_success_replaces_failure_and_non_requests_are_absent(client, druks_db):
    note = await Note.create(body="Recovered")
    failed = await seed_run(druks_db, kind=Summarize.kind, subject=note, state="failed")
    failed.created_at = datetime(2026, 1, 1, tzinfo=UTC)
    other = await Account.get_or_create(druks_db, "another@example.invalid")
    await seed_run(
        druks_db, kind=Summarize.kind, subject=note, state="finished", account_id=other.id
    )
    await seed_run(druks_db, kind=Summarize.kind, state="scheduled")
    for request, requested_at in [
        ({"presentation": "in_app"}, None),
        ({"label": "Internal wait"}, datetime.now(UTC)),
        ({"presentation": ""}, datetime.now(UTC)),
    ]:
        run = await seed_run(
            druks_db, kind=Summarize.kind, state="parked", input_gate="wait", input_request=request
        )
        run.input_requested_at = requested_at
    await druks_db.flush()

    assert overview(client) == {
        "needsYou": {"total": 0, "rows": []},
        "running": {"total": 0, "rows": []},
        "failed": {"total": 0, "rows": []},
        "questions": [],
        "lastFinishedAt": None,
        "lastFailedAt": None,
    }


async def test_subjectless_runs_and_orphans_stay_visible(client, druks_db):
    first = await seed_run(druks_db, kind=Summarize.kind)
    second = await seed_run(druks_db, kind=Summarize.kind)
    orphan = Run(
        account_id=first.account_id,
        id=str(uuid7()),
        kind=Summarize.kind,
        created_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    druks_db.add(orphan)
    await druks_db.flush()

    body = overview(client)

    assert body["running"]["total"] == 2
    assert {row["run"] for row in body["running"]["rows"]} == {first.id, second.id}
    assert body["failed"]["total"] == 1
    assert body["failed"]["rows"][0]["run"] == orphan.id
    assert body["failed"]["rows"][0]["state"] == "orphaned"
    assert body["failed"]["rows"][0]["subjectId"] is None


async def test_own_and_default_account_runs_count_before_preview_limits(client, druks_db):
    service = await Account.get_or_create(druks_db, "service@example.invalid")
    other = await Account.get_or_create(druks_db, "another@example.invalid")
    operator = await Account.get_or_create(druks_db, "op@example.com")
    my_runs = set()
    for account in [other] * 6 + [operator] * 3 + [service] * 2:
        run = await seed_run(druks_db, kind=Summarize.kind, account_id=account.id)
        if account != other:
            my_runs.add(run.id)

    running = overview(client)["running"]

    assert running["total"] == 5
    assert len(running["rows"]) == 4
    assert {row["run"] for row in running["rows"]} <= my_runs


async def test_a_waiting_review_that_names_an_approver_needs_the_approver_alone(client, druks_db):
    service = await Account.get_or_create(druks_db, "service@example.invalid")
    other = await Account.get_or_create(druks_db, "another@example.invalid")
    operator = await Account.get_or_create(druks_db, "op@example.com")
    review = {"presentation": "in_app"}
    for_me = await seed_run(
        druks_db,
        kind=Summarize.kind,
        state="parked",
        input_gate="review",
        input_request={**review, "approver": operator.username},
        account_id=other.id,
    )
    for starter in (operator, service):
        await seed_run(
            druks_db,
            kind=Summarize.kind,
            state="parked",
            input_gate="review",
            input_request={**review, "approver": other.username},
            account_id=starter.id,
        )
    # A run that failed while it waited keeps its ask, and shows to its account.
    failed = await seed_run(
        druks_db,
        kind=Summarize.kind,
        state="failed",
        input_gate="review",
        input_request={**review, "approver": other.username},
        account_id=operator.id,
    )

    body = overview(client)

    assert [row["run"] for row in body["needsYou"]["rows"]] == [for_me.id]
    assert waiting(client) == {"total": 1, "byPage": {}, "byApp": {"field_notes": 1}}
    assert [row["run"] for row in body["failed"]["rows"]] == [failed.id]


async def test_recorded_times_follow_the_run_account(client, druks_db):
    operator = await Account.get_or_create(druks_db, "op@example.com")
    other = await Account.get_or_create(druks_db, "another@example.invalid")
    for account, day in [(operator, 1), (other, 2)]:
        run = await seed_run(druks_db, kind=Summarize.kind, account_id=account.id, state="finished")
        for event_type in ("workflow.finished", "workflow.failed"):
            druks_db.add(
                Event(
                    type=event_type,
                    payload={"run": run.id, "kind": run.kind},
                    created_at=datetime(2026, 1, day, tzinfo=UTC),
                )
            )
    await druks_db.flush()

    body = overview(client)

    assert body["lastFinishedAt"] == body["lastFailedAt"] == "2026-01-01T00:00:00Z"


async def test_app_filter_scopes_counts_previews_and_recorded_times(client, druks_db):
    run = await seed_run(druks_db, kind=Summarize.kind)
    await seed_run(druks_db, kind="uninstalled.sweep")
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    for kind, event_type, offset in [
        ("field_notes.summarize", "workflow.finished", 0),
        ("field_notes.summarize", "workflow.failed", 1),
        ("field_notes.summarize", "agent.failed", 9),
        ("software_factory.build", "workflow.finished", 2),
        ("software_factory.build", "workflow.failed", 3),
        ("uninstalled.sweep", "workflow.finished", 10),
        ("uninstalled.sweep", "workflow.failed", 10),
    ]:
        druks_db.add(
            Event(
                type=event_type,
                payload={"run": run.id, "kind": kind},
                created_at=timestamp + timedelta(days=offset),
            )
        )
    await druks_db.flush()

    body = overview(client)
    assert body["running"]["total"] == 1
    assert body["lastFinishedAt"] == "2026-01-03T00:00:00Z"
    assert body["lastFailedAt"] == "2026-01-04T00:00:00Z"
    filtered = overview(client, "field_notes")
    assert filtered["running"]["total"] == 1
    assert filtered["running"]["rows"][0]["app"] == "field_notes"
    assert filtered["lastFinishedAt"] == "2026-01-01T00:00:00Z"
    assert filtered["lastFailedAt"] == "2026-01-02T00:00:00Z"
    empty = overview(client, "software_factory")
    assert empty["running"] == {"total": 0, "rows": []}
    assert empty["lastFinishedAt"] == "2026-01-03T00:00:00Z"
    assert client.get("/api/dashboard/overview?app=uninstalled").status_code == 404
    assert client.get("/api/dashboard/overview?app=").status_code == 404


async def test_a_failure_with_no_text_of_its_own_shows_the_last_error_of_its_agent(
    client, druks_db
):
    note = await Note.create(body="Fan noise on rack 3.")
    run = await seed_run(druks_db, kind=Summarize.kind, subject=note, state="failed")
    call = await seed_call(druks_db, run=run, agent="summarize")
    call.last_error = "The sandbox ran out of disk."
    await druks_db.flush()

    [row] = overview(client)["failed"]["rows"]

    assert row["failure"] == "The sandbox ran out of disk."


async def test_preview_bounds_text_and_preserves_request_identity(client, druks_db):
    note = await Note.create(body="s" * 300)
    run = await seed_run(
        druks_db,
        kind=Summarize.kind,
        subject=note,
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app", "label": "r" * 300, "questions": ["private"]},
        failure="f" * 4000,
    )
    run.input_requested_at = datetime(2026, 1, 1, tzinfo=UTC)
    call = await seed_call(druks_db, run=run, agent="summarize")
    druks_db.add(
        Artifact(agent_call_id=call.id, kind="markdown", title="a" * 300, path="private.md")
    )
    await druks_db.flush()

    [row] = overview(client)["needsYou"]["rows"]

    assert row["run"] == run.id
    assert row["parkedAt"] == "2026-01-01T00:00:00Z"
    assert row["requestLabel"] == "r" * 240
    assert len(row["subjectKey"]) <= 240
    assert row["artifactTitle"] == "a" * 240
    assert row["failure"] == "f" * 2048
    assert "private" not in str(row)
    assert "transcript" not in str(row)


async def test_an_open_question_of_a_web_chat_waits_until_the_person_writes(client, druks_db):
    account = await Account.get_or_create(druks_db, "op@example.com")
    chats = []
    for body in ("Price the renewal", "Plan the call", "Try the draft"):
        chat = await Conversation.create(druks_db, account_id=account.id, body=body)
        await chat.create_message(
            druks_db,
            "",
            role=MessageRole.ASSISTANT,
            question={"question": f"{body}?", "choices": [], "fields": []},
        )
        chats.append(chat)
    answer = await chats[1].create_message(druks_db, "Tomorrow")
    answer.created_at = datetime.now(UTC) + timedelta(minutes=1)
    note = await chats[0].create_message(druks_db, "The task finished.", is_internal=True)
    note.created_at = datetime.now(UTC) + timedelta(minutes=1)
    chats[2].kind = ConversationKind.PREVIEW
    await druks_db.flush()

    [question] = overview(client)["questions"]

    assert (question["conversation"], question["question"]) == (chats[0].id, "Price the renewal?")
    assert waiting(client) == {"total": 1, "byPage": {}, "byApp": {}}

    reply = await chats[0].create_message(druks_db, "Use the annual price.")
    reply.created_at = datetime.now(UTC) + timedelta(minutes=2)
    await druks_db.flush()

    assert waiting(client) == {"total": 0, "byPage": {}, "byApp": {}}


async def test_a_newer_finish_of_its_workflow_ends_the_failure_of_a_run_with_no_subject(
    client, druks_db
):
    failed = await seed_run(druks_db, kind=Summarize.kind, state="failed")
    failed.created_at = datetime.now(UTC) - timedelta(hours=1)
    coworker = await Account.get_or_create(druks_db, "another@example.invalid")
    await seed_run(druks_db, kind=Summarize.kind, state="finished", account_id=coworker.id)
    before = overview(client)["failed"]["total"]

    await seed_run(druks_db, kind=Summarize.kind, state="finished")

    assert (before, overview(client)["failed"]["total"]) == (1, 0)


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
                conversation_id=chat.id,
                tool="removed_app_scan",
                arguments={"repo": "acme/api"},
                cron="0 8 * * 1-5",
                tool_names=["removed_app_scan"],
            )
        )
        Reminder.create(druks_db, chat, owner, body="Call Fabrikam", cron="30 8 * * *")
    monkeypatch.setattr(
        DBOS,
        "list_schedules_async",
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
    # The owner can still delete a schedule whose tool is gone.
    assert (schedule["tool"], schedule["fields"]) == ("removed_app_scan", [])
    [reminder] = answer["reminders"]
    assert (reminder["body"], reminder["cron"]) == ("Call Fabrikam", "30 8 * * *")
