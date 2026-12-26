import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from conftest import connect_provider
from dbos import DBOS
from druks.accounts.models import Account
from druks.api import dashboard
from druks.apps import loader
from druks.chat.enums import ConversationKind, MessageRole
from druks.chat.models import Conversation, Reminder
from druks.contrib.software_factory.workflows import Build
from druks.core.tasks import warn_before_logins_expire
from druks.durable.dbos_state import workflow_events, workflow_status
from druks.durable.models import Artifact, Run
from druks.events.models import Event
from druks.harnesses.connections import connect_subscription
from druks.harnesses.datastructures import CompletedConnect
from druks.harnesses.providers import AnthropicProvider, OpenAiProvider
from druks.models import Base
from druks.notifications.models import Notification
from druks.schedules.models import Schedule
from druks.teams.models import Team
from druks.testing import asgi_client, configure_app_for_test, make_settings, seed_call, seed_run
from druks.user_settings.models import SettingsOverride
from druks.workflows import AskReply, current_workflow
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize, Survey
from fastapi.testclient import TestClient
from sqlalchemy import update
from test_manifest_apps import POST_LISTS, add_row, load_records, mount_app_files, seed_question


@pytest.fixture
def client(tmp_path, druks_db):
    app = configure_app_for_test(settings=make_settings(tmp_path))
    with TestClient(app) as client:
        yield client


def waiting(client):
    response = client.get("/api/dashboard/waiting")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def inbox(client):
    response = client.get("/api/dashboard/inbox")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def updates(client):
    response = client.get("/api/dashboard/updates")
    assert response.status_code == 200
    return response.json()


def done(client, **params):
    response = client.get("/api/dashboard/done", params=params)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json()


async def test_done_pairs_each_answer_with_its_question_and_document(
    client, druks_db, summarize, monkeypatch
):
    run = await druks_db.get(Run, summarize.workflow_id)
    coworker = await Account.get_or_create(druks_db, "lee@example.com")
    replies = [
        {"action": "request_changes", "answered_by": coworker.username, "note": "Add the date."},
        {"action": "approve", "answered_by": run.account.username},
    ]
    monkeypatch.setattr(DBOS, "recv_async", AsyncMock(side_effect=replies))
    for version in ("First", "Second"):
        call = await seed_call(druks_db, run, "summarize")
        druks_db.add(
            Artifact(agent_call_id=call.id, title=version, kind="markdown", path="gist.md")
        )
        await druks_db.flush()
        await summarize.review(context=f"{version} draft")

    page = done(client, limit=1)
    [latest] = page["items"]
    assert page["hasMore"]
    assert latest["isApproval"]
    assert (latest["action"], latest["username"]) == ("approve", "op@example.com")
    assert (latest["context"], latest["artifactTitle"]) == ("Second draft", "Second")
    assert latest["title"] == (await summarize.subject).key
    earlier = done(client, before=latest["doneAt"], before_id=latest["id"], limit=1)
    [first] = earlier["items"]
    assert not earlier["hasMore"]
    assert (first["context"], first["artifactTitle"]) == ("First draft", "First")
    assert (first["action"], first["username"], first["note"]) == (
        "request_changes",
        coworker.username,
        "Add the date.",
    )
    assert datetime.fromisoformat(first["doneAt"]) <= datetime.fromisoformat(latest["doneAt"])


async def test_done_uses_the_approver_of_each_round(client, druks_db, summarize, monkeypatch):
    other = await Account.get_or_create(druks_db, "other@example.com")
    replies = [
        {"action": "approve", "answered_by": other.username},
        {"action": "approve", "answered_by": "op@example.com"},
    ]
    monkeypatch.setattr(DBOS, "recv_async", AsyncMock(side_effect=replies))
    await summarize.review(context="Their draft", approver=other.username)
    await summarize.review(context="My draft", approver="op@example.com")

    [answer] = done(client)["items"]
    assert answer["context"] == "My draft"


async def test_done_pages_past_a_notice_and_an_unnamed_answer_in_the_same_second(
    client, druks_db, summarize, monkeypatch
):
    account = await Account.get_for_username(druks_db, "op@example.com")
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    monkeypatch.setattr(DBOS, "recv_async", AsyncMock(return_value={"action": "approve"}))
    await summarize.review()
    [answer] = done(client)["items"]
    notice = await Notification.create(
        druks_db,
        account_id=account.id,
        reason="subscription.disconnected",
        body="Sign in again.",
        login_name="OpenAI",
    )
    notice.closed_by = admin.id
    notice.closed_at = datetime.fromisoformat(answer["doneAt"])
    await druks_db.flush()

    [closed] = done(client, limit=1)["items"]
    assert (closed["id"], closed["username"]) == (notice.id, admin.username)
    [earlier] = done(client, before=closed["doneAt"], before_id=closed["id"])["items"]
    assert (earlier["id"], earlier["username"]) == (answer["id"], None)


async def test_done_includes_a_workflow_file_without_a_row(
    manifests, client, druks_db, direct_steps, monkeypatch
):
    (manifests / "check-stock-levels.yaml").write_text(
        "apiVersion: druks/v1\nkind: Workflow\nname: check-stock-levels\n"
        'runs: {onDemand: true}\nsteps: [{name: check, run: "true"}]\n'
    )
    loader.load_installed_apps()
    run = await seed_run(druks_db, kind="check-stock-levels")
    workflow = run.workflow()
    workflow._workflow_id = run.id
    token = current_workflow.set(workflow)
    reply = {"action": "continue", "answered_by": run.account.username}
    monkeypatch.setattr(DBOS, "recv_async", AsyncMock(return_value=reply))
    try:
        await AskReply.wait(input_request={"presentation": "in_app", "label": "Check now?"})
    finally:
        current_workflow.reset(token)

    [item] = done(client)["items"]
    assert (item["run"], item["app"], item["title"]) == (run.id, None, "Check stock levels")
    assert (item["question"], item["action"]) == ("Check now?", "continue")


async def test_updates_keep_only_my_current_failure_and_its_notice(client, druks_db):
    mine = await Note.create(body="Review the plan")
    failed = await seed_run(
        druks_db, kind=Summarize.kind, subject=mine, state="failed", failure="Disk full."
    )
    notice = await Notification.create(
        druks_db,
        account_id=failed.account_id,
        run_id=failed.id,
        reason="run.failed",
        body="Failed.",
    )
    other = await Account.get_or_create(druks_db, "other@example.com")
    await seed_run(
        druks_db,
        kind=Summarize.kind,
        account_id=other.id,
        state="failed",
        subject=await Note.create(body="Other note"),
        failure="Other failure.",
    )

    [item] = updates(client)
    assert (item["run"], item["title"], item["failure"]) == (failed.id, mine.key, "Disk full.")
    assert item["unreadNotification"] == notice.id
    assert item["canRetry"]
    assert waiting(client)["total"] == 0
    assert client.post(f"/api/notifications/{notice.id}/read").status_code == 204
    assert updates(client) == [{**item, "unreadNotification": None}]

    await seed_run(druks_db, kind=Summarize.kind, subject=mine, state="finished")
    assert updates(client) == []


async def test_a_workflow_without_a_row_has_only_its_own_events_and_latest_failure(
    manifests, client, druks_db
):
    (manifests / "check-stock-levels.yaml").write_text(
        "apiVersion: druks/v1\nkind: Workflow\nname: check-stock-levels\n"
        'runs: {onDemand: true}\nsteps: [{name: check, run: "true"}]\n'
    )
    loader.load_installed_apps()
    first = await seed_run(druks_db, kind="check-stock-levels", state="failed")
    last = await seed_run(druks_db, kind=first.kind, state="failed")
    for run, topic in [(first, "old"), (last, "started"), (last, "checked")]:
        await Event.emit(druks_db, type=topic, run=run.id, kind=run.kind)

    [item] = updates(client)
    assert (item["run"], item["workflow"], item["unreadNotification"]) == (last.id, last.kind, None)
    events = client.get(f"/api/runs/{last.id}/events").json()
    assert [event["topic"] for event in events] == ["checked", "started"]

    await seed_run(druks_db, kind=last.kind, state="finished")
    assert updates(client) == []


async def test_a_quota_wait_leaves_updates_when_the_phase_changes(client, druks_db):
    run = await seed_run(druks_db, kind=Summarize.kind, subject=await Note.create(body="A note"))
    await seed_call(druks_db, run, "summarize", model="anthropic/claude", status="failed")
    resumes = Base.utc_now() + timedelta(hours=2)
    for key, value in [("phase", "waiting_for_quota"), ("phase_ends_at", resumes.isoformat())]:
        await druks_db.execute(
            workflow_events.insert().values(
                workflow_uuid=run.id,
                key=key,
                value=json.dumps(value),
                serialization="portable_json",
            )
        )
    notice = await Notification.create(
        druks_db, account_id=run.account_id, reason="run.quota_wait", body="Wait.", run_id=run.id
    )

    [item] = updates(client)
    assert item["provider"] == "Anthropic"
    assert datetime.fromisoformat(item["resumesAt"]) == resumes
    assert item["unreadNotification"] == notice.id

    await druks_db.execute(
        update(workflow_events)
        .where(workflow_events.c.workflow_uuid == run.id, workflow_events.c.key == "phase")
        .values(value=json.dumps("agent_running"))
    )
    assert updates(client) == []


async def test_inbox_lists_all_six_questions_counted_by_the_dock(client, druks_db):
    runs = []
    kinds = [Summarize.kind] * 4 + [Survey.kind, Build.kind]
    for day, kind in enumerate(kinds, start=1):
        run = await seed_run(
            druks_db,
            kind=kind,
            state="parked",
            input_gate="review",
            input_request={"presentation": "in_app"},
        )
        run.input_requested_at = datetime(2026, 1, day, tzinfo=UTC)
        runs.append(run.id)
    await seed_run(
        druks_db,
        kind="uninstalled.sweep",
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app"},
    )

    assert [item["run"] for item in inbox(client)] == list(reversed(runs))
    assert waiting(client) == {
        "total": 6,
        "byPage": {},
        "byApp": {"field_notes": 5, "software_factory": 1},
    }


async def test_inbox_orders_the_callers_chat_and_workflow_questions_together(client, druks_db):
    run = await seed_run(
        druks_db,
        kind=Summarize.kind,
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app"},
    )
    run.input_requested_at = datetime(2026, 1, 2, tzinfo=UTC)
    for day, username in enumerate(("op@example.com", "other@example.com", "op@example.com"), 1):
        owner = await Account.get_or_create(druks_db, username)
        chat = await Conversation.create(druks_db, account_id=owner.id)
        message = await chat.create_message(
            druks_db, "", role=MessageRole.ASSISTANT, question={"question": f"Day {day}?"}
        )
        message.created_at = datetime(2026, 1, day, tzinfo=UTC)
    await druks_db.flush()

    newest, middle, oldest = inbox(client)
    assert (newest["title"], middle["run"], oldest["title"]) == ("Day 3?", run.id, "Day 1?")
    assert waiting(client)["total"] == 3


async def test_a_login_notice_counts_until_its_owner_signs_in_again(client, druks_db, monkeypatch):
    expires_at = Base.utc_now() + timedelta(days=2)
    for email in ("other@example.com", "op@example.com"):
        await connect_provider(
            AnthropicProvider,
            {"claudeAiOauth": {"accessToken": "old"}},
            provider_email=email,
            refresh_token_expires_at=expires_at,
        )
    await warn_before_logins_expire._function()

    [item] = inbox(client)
    assert item["reason"] == "subscription.login_expiring"
    assert item["loginName"] == "Anthropic"
    assert datetime.fromisoformat(item["loginExpiresAt"]) == expires_at
    assert item["unreadNotification"] == item["id"]
    assert waiting(client) == {"total": 1, "byApp": {}, "byPage": {}}
    assert client.post(f"/api/notifications/{item['id']}/read").status_code == 204
    assert inbox(client) == [{**item, "unreadNotification": None}]
    assert waiting(client)["total"] == 1

    account = await Account.get_for_username(druks_db, "op@example.com")
    completed = CompletedConnect(
        payload={"claudeAiOauth": {"accessToken": "new", "scopes": ["user:inference"]}},
        provider_email=account.username,
        expires_at=None,
        refresh_token_expires_at=expires_at + timedelta(days=30),
        account_id=account.id,
    )
    monkeypatch.setattr(AnthropicProvider, "refresh_catalog", AsyncMock())
    await connect_subscription(druks_db, AnthropicProvider(), account, completed)

    assert inbox(client) == []
    assert waiting(client)["total"] == 0
    notice = await druks_db.get(Notification, item["id"])
    assert notice.closed_by == account.id
    assert notice.closed_at
    [closed] = done(client)["items"]
    assert (closed["id"], closed["username"]) == (notice.id, account.username)
    assert datetime.fromisoformat(closed["doneAt"]) == notice.closed_at


async def test_a_second_login_has_its_own_warning_and_reconnect(
    client, druks_db, monkeypatch, tmp_path
):
    expires_at = Base.utc_now() + timedelta(days=1)
    await connect_provider(
        AnthropicProvider,
        {"claudeAiOauth": {"accessToken": "old"}},
        refresh_token_expires_at=expires_at,
    )
    await connect_provider(
        OpenAiProvider, {"tokens": {"access_token": "old"}}, refresh_token_expires_at=expires_at
    )
    await warn_before_logins_expire._function()
    warnings = {item["loginName"]: item for item in inbox(client)}
    assert set(warnings) == {"Anthropic", "OpenAI"}

    settings = make_settings(tmp_path, providers={"anthropic": {"sign_in": "setup_token"}})
    monkeypatch.setattr("druks.harnesses.providers.get_settings", lambda: settings)
    response = client.post(
        "/api/providers/anthropic/sign-in/token", json={"token": "sk-ant-oat01-pasted"}
    )

    assert response.status_code == 200
    assert inbox(client) == [warnings["OpenAI"]]


async def test_opening_a_question_marks_only_the_callers_notice_for_that_round(client, druks_db):
    run = await seed_run(
        druks_db,
        kind=Summarize.kind,
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app"},
    )
    other = await Account.get_or_create(druks_db, "other@example.com")
    asked_at = run.input_requested_at
    notices = [
        await Notification.create(
            druks_db,
            account_id=account_id,
            reason=reason,
            body="Review the plan",
            run_id=run.id,
            run_parked_at=parked_at,
        )
        for account_id, reason, parked_at in (
            (run.account_id, "gate.parked", asked_at),
            (other.id, "gate.parked", asked_at),
            (run.account_id, "gate.parked", asked_at - timedelta(days=1)),
            (run.account_id, "workflow.started", asked_at),
        )
    ]
    mine, theirs, *_ = notices
    assert inbox(client)[0]["unreadNotification"] == mine.id
    assert client.post(f"/api/notifications/{theirs.id}/read").status_code == 404
    assert client.post(f"/api/notifications/{mine.id}/read").status_code == 204
    assert not inbox(client)[0]["unreadNotification"]
    for notice in notices:
        await druks_db.refresh(notice)
    assert mine.read_at
    assert not any(notice.read_at for notice in notices[1:])


async def test_inbox_keeps_both_questions_on_one_row(manifests, declared_services, druks_db):
    records = await load_records(
        manifests,
        druks_db,
        "post_inbox",
        POST_LISTS
        + """
  - name: check
    record: Post
    steps: [{name: check, run: "true"}]
""",
    )
    account = await Account.get_or_create(druks_db, "op@example.com")
    post_id = await add_row(druks_db, records.Post, {"code": "video"})
    post = await druks_db.get(records.Post, post_id)
    first = await seed_question(druks_db, "post_inbox.publish", post, account)
    second = await seed_question(druks_db, "post_inbox.check", post, account)
    second.input_request = {**second.input_request, "label": "Approve the post"}
    await druks_db.flush()
    table = records.Post.__table__
    await druks_db.execute(update(table).where(table.c.id == post_id).values(name="Launch video"))
    await druks_db.refresh(post)

    api = mount_app_files(account)
    api.include_router(dashboard.router)
    async with asgi_client(api) as client:
        items = (await client.get("/api/dashboard/inbox")).json()
        counts = (await client.get("/api/dashboard/waiting")).json()

    assert [item["run"] for item in items] == [second.id, first.id]
    assert items[0]["question"] == "Approve the post"
    assert items[0]["subjectLabel"] == "Post"
    assert items[0]["title"] == "Launch video"
    assert [link["label"] for link in items[0]["parents"]] == ["Posts"]
    assert counts == {"total": 2, "byApp": {"post_inbox": 1}, "byPage": {"/post_inbox/post": 1}}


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
        input_request={"presentation": "external", "label": "Check the order"},
    )

    [question] = inbox(client)
    assert (question["app"], question["question"]) == (None, "Check the order")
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
        assert anonymous.get("/api/dashboard/inbox").status_code == 401
        assert anonymous.get("/api/dashboard/waiting").status_code == 401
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
    await seed_run(
        druks_db,
        kind=Survey.kind,
        state="parked",
        input_gate="review",
        input_request={"presentation": "in_app"},
    )
    schedules = client.get("/api/dashboard/schedules").json()["rows"]
    assert Summarize.kind not in {schedule["kind"] for schedule in schedules}
    assert inbox(client) == []
    assert waiting(client) == {"total": 0, "byPage": {}, "byApp": {}}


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
    assert [item["run"] for item in inbox(client)] == [for_me.id]
    assert waiting(client) == {"total": 1, "byPage": {}, "byApp": {"field_notes": 1}}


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

    [question] = inbox(client)

    assert (question["conversation"], question["title"]) == (chats[0].id, "Price the renewal?")
    assert waiting(client) == {"total": 1, "byPage": {}, "byApp": {}}

    reply = await chats[0].create_message(druks_db, "Use the annual price.")
    reply.created_at = datetime.now(UTC) + timedelta(minutes=2)
    await druks_db.flush()

    assert inbox(client) == []
    assert waiting(client) == {"total": 0, "byPage": {}, "byApp": {}}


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
