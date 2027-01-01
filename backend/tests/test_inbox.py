import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from conftest import connect_provider
from dbos import DBOS
from druks.accounts.models import Account
from druks.apps import loader
from druks.chat.enums import ConversationKind, ConversationSource, MessageRole
from druks.chat.models import Conversation
from druks.chat.workflows import RunTask
from druks.contrib.software_factory.workflows import Build
from druks.core.tasks import warn_before_logins_expire
from druks.durable.dbos_state import workflow_events
from druks.durable.models import Artifact, Run
from druks.events.models import Event
from druks.harnesses.connections import connect_subscription
from druks.harnesses.datastructures import CompletedConnect
from druks.harnesses.providers import AnthropicProvider, OpenAiProvider
from druks.inbox.routes import router
from druks.models import Base
from druks.notifications.models import Notification
from druks.testing import asgi_client, configure_app_for_test, make_settings, seed_call, seed_run
from druks.workflows import AskReply, current_workflow
from druks_field_notes.models import Note
from druks_field_notes.workflows import Summarize, Survey
from fastapi.testclient import TestClient
from sqlalchemy import delete, update
from test_manifest_apps import POST_LISTS, add_row, load_records, mount_app_files, seed_question


@pytest.fixture
def client(tmp_path, druks_db):
    app = configure_app_for_test(settings=make_settings(tmp_path))
    with TestClient(app) as client:
        yield client


def waiting(client):
    response = client.get("/api/inbox/waiting")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def needs_you(client):
    response = client.get("/api/inbox/needs-you")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def updates(client):
    response = client.get("/api/inbox/updates")
    assert response.status_code == 200
    return response.json()


def done(client, **params):
    response = client.get("/api/inbox/done", params=params)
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
    subscription = await connect_provider(OpenAiProvider, {"tokens": {"access_token": "new"}})
    notice = await Notification.create(
        druks_db,
        account_id=account.id,
        reason="subscription.disconnected",
        body="Sign in again.",
        subscription_id=subscription.id,
    )
    notice.resolved_by = admin.id
    notice.resolved_at = datetime.fromisoformat(answer["doneAt"])
    await druks_db.flush()

    [resolved] = done(client, limit=1)["items"]
    assert (resolved["id"], resolved["username"]) == (notice.id, admin.username)
    [earlier] = done(client, before=resolved["doneAt"], before_id=resolved["id"])["items"]
    assert (earlier["id"], earlier["username"]) == (answer["id"], None)


async def test_done_names_the_changed_fields_of_an_approval_that_is_not_valid(
    client, summarize, monkeypatch
):
    reply = {
        "action": "continue",
        "answered_by": "op@example.com",
        "changed_fields": {"body": "Body"},
    }
    monkeypatch.setattr(DBOS, "recv_async", AsyncMock(return_value=reply))
    await AskReply.wait(
        input_request={"presentation": "in_app", "label": "Approve?", "approves": "approval"}
    )

    [item] = done(client)["items"]
    assert item["changedFields"] == {"body": "Body"}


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


async def test_a_coworkers_run_does_not_end_the_failure_of_my_workflow_without_a_row(
    client, druks_db
):
    failed = await seed_run(druks_db, kind=Summarize.kind, state="failed")
    coworker = await Account.get_or_create(druks_db, "another@example.invalid")
    await seed_run(druks_db, kind=Summarize.kind, state="finished", account_id=coworker.id)
    assert [item["run"] for item in updates(client)] == [failed.id]

    await seed_run(druks_db, kind=Summarize.kind, state="finished")
    assert updates(client) == []


async def test_a_task_does_not_end_the_failure_of_another_item_or_another_chat(
    client, druks_db, monkeypatch
):
    monkeypatch.setattr(Run, "list_inputs", AsyncMock(return_value={}))
    account = await Account.get_or_create(druks_db, "op@example.com")
    first, second = [await Conversation.create(druks_db, account_id=account.id) for _ in range(2)]

    async def seed_task(chat, schedule_id, item, state):
        run = await seed_run(druks_db, kind=RunTask.kind, state=state)
        run.conversation_id = chat.id
        run.schedule_id = schedule_id
        run.schedule_item = item
        await druks_db.flush()
        return run.id

    api = (first, "repos", {"item": "acme/api"})
    others = [(first, "repos", {"item": "acme/site"}), (first, None, None), (second, None, None)]
    api_failure = await seed_task(*api, "failed")
    failures = {await seed_task(*work, "failed") for work in others}
    assert {item["run"] for item in updates(client)} == {api_failure, *failures}

    await seed_task(*api, "finished")
    assert {item["run"] for item in updates(client)} == failures


async def test_a_later_task_of_a_schedule_ends_the_failure_of_its_item_in_another_chat(
    client, druks_db, monkeypatch
):
    monkeypatch.setattr(Run, "list_inputs", AsyncMock(return_value={}))
    account = await Account.get_or_create(druks_db, "op@example.com")

    # Each run of a schedule that reports in a room has a conversation of its own.
    for state, updated in (("failed", 1), ("finished", 0)):
        chat = await Conversation.create(druks_db, account_id=account.id)
        run = await seed_run(druks_db, kind=RunTask.kind, state=state)
        run.conversation_id = chat.id
        run.schedule_id, run.schedule_item = "repos", {"item": "acme/api"}
        await druks_db.flush()
        assert len(updates(client)) == updated


async def test_the_update_of_a_failed_task_names_its_task_and_its_item(
    client, druks_db, monkeypatch
):
    for_item, for_all = [
        await seed_run(druks_db, kind=RunTask.kind, state="failed") for _ in range(2)
    ]
    for task in (for_item, for_all):
        chat = await Conversation.create(druks_db, account_id=task.account_id)
        task.conversation_id = chat.id
    workflow = await seed_run(druks_db, kind=Summarize.kind, state="failed")
    await druks_db.flush()
    inputs = {
        for_item.id: {"task": "Check for new releases.", "item": "acme/api"},
        for_all.id: {"task": "Send me the price.", "item": None},
    }
    list_inputs = AsyncMock(
        side_effect=lambda run_ids: {run_id: inputs[run_id] for run_id in run_ids}
    )
    monkeypatch.setattr(Run, "list_inputs", list_inputs)

    named = {item["run"]: (item["task"], item["item"]) for item in updates(client)}

    assert named == {
        for_item.id: ("Check for new releases.", "acme/api"),
        for_all.id: ("Send me the price.", None),
        workflow.id: (None, None),
    }
    # One read gives the inputs of every task in the list.
    [read] = [call.args[0] for call in list_inputs.await_args_list if call.args[0]]
    assert sorted(read) == sorted(inputs)


async def test_updates_show_a_run_that_dbos_lost_and_the_last_error_of_an_agent(client, druks_db):
    failed = await seed_run(druks_db, kind=Summarize.kind, state="failed")
    await seed_call(
        druks_db, failed, "summarize", status="failed", last_error="The sandbox ran out of disk."
    )
    lost = Run(id="lost", kind=Survey.kind, account_id=failed.account_id)
    druks_db.add(lost)
    await druks_db.flush()

    failures = {item["run"]: item["failure"] for item in updates(client)}
    assert failures == {failed.id: "The sandbox ran out of disk.", lost.id: None}


async def test_a_failure_leaves_updates_with_its_row(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "post_updates", POST_LISTS)
    account = await Account.get_or_create(druks_db, "op@example.com")
    post_id = await add_row(druks_db, records.Post, {"code": "video", "name": "Launch video"})
    post = await druks_db.get(records.Post, post_id)
    failed = await seed_run(
        druks_db, kind="post_updates.publish", subject=post, state="failed", account_id=account.id
    )
    api = mount_app_files(account)
    api.include_router(router)
    async with asgi_client(api) as client:
        [item] = (await client.get("/api/inbox/updates")).json()
        assert (item["run"], item["title"], item["subjectLabel"]) == (
            failed.id,
            "Launch video",
            "Post",
        )

        table = records.Post.__table__
        await druks_db.execute(delete(table).where(table.c.id == post_id))
        assert (await client.get("/api/inbox/updates")).json() == []


async def test_a_failure_leaves_updates_with_the_row_of_a_python_app(client, druks_db):
    note = await Note.create(body="Launch notes")
    failed = await seed_run(druks_db, kind=Summarize.kind, subject=note, state="failed")
    assert [item["run"] for item in updates(client)] == [failed.id]

    await note.delete()
    assert updates(client) == []


async def test_a_quota_wait_leaves_updates_when_the_phase_changes(client, druks_db):
    run = await seed_run(druks_db, kind=Summarize.kind, subject=await Note.create(body="A note"))
    # The provider refused no call of this run. Its last call used another provider.
    await seed_call(druks_db, run, "summarize", model="openai/gpt-5.5")
    started = Base.utc_now() - timedelta(minutes=5)
    resumes = Base.utc_now() + timedelta(hours=2)
    for key, value in [
        ("phase", "waiting_for_quota"),
        ("phase_model", "anthropic/claude"),
        ("phase_started_at", started.isoformat()),
        ("phase_ends_at", resumes.isoformat()),
    ]:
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
    assert (item["phase"], item["provider"]) == ("waiting_for_quota", "Anthropic")
    assert datetime.fromisoformat(item["at"]) == started
    assert datetime.fromisoformat(item["resumesAt"]) == resumes
    assert item["unreadNotification"] == notice.id

    await druks_db.execute(
        update(workflow_events)
        .where(workflow_events.c.workflow_uuid == run.id, workflow_events.c.key == "phase")
        .values(value=json.dumps("agent_running"))
    )
    assert updates(client) == []


async def _seed_credit_wait(druks_db, **facts):
    """A run that waits for credit on an Anthropic API key. It still has the end of an
    earlier wait for a quota."""
    run = await seed_run(druks_db, kind=Summarize.kind, **facts)
    stale_end = Base.utc_now() + timedelta(hours=2)
    for key, value in [
        ("phase", "waiting_for_credit"),
        ("phase_model", "anthropic/claude"),
        ("phase_started_at", Base.utc_now().isoformat()),
        ("phase_ends_at", stale_end.isoformat()),
    ]:
        await druks_db.execute(
            workflow_events.insert().values(
                workflow_uuid=run.id,
                key=key,
                value=json.dumps(value),
                serialization="portable_json",
            )
        )
    return run


@pytest.mark.parametrize("ending", ["another_phase", "cancel"])
async def test_a_credit_wait_has_its_provider_and_no_time_until_the_wait_ends(
    client, druks_db, ending
):
    run = await _seed_credit_wait(druks_db, subject=await Note.create(body="A note"))
    notice = await Notification.create(
        druks_db, account_id=run.account_id, reason="run.credit_wait", body="Wait.", run_id=run.id
    )
    # The notification of an earlier wait for a quota is not the notification of this wait.
    await Notification.create(
        druks_db, account_id=run.account_id, reason="run.quota_wait", body="Wait.", run_id=run.id
    )
    other = await Account.get_or_create(druks_db, "other@example.com")
    await _seed_credit_wait(
        druks_db, account_id=other.id, subject=await Note.create(body="Other note")
    )

    [item] = updates(client)
    assert (item["run"], item["phase"], item["provider"]) == (
        run.id,
        "waiting_for_credit",
        "Anthropic",
    )
    assert (item["resumesAt"], item["failure"], item["canRetry"]) == (None, None, False)
    assert item["unreadNotification"] == notice.id

    if ending == "cancel":
        await run.cancel()
    else:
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

    assert [item["run"] for item in needs_you(client)] == list(reversed(runs))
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

    newest, middle, oldest = needs_you(client)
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

    [item] = needs_you(client)
    assert item["reason"] == "subscription.login_expiring"
    assert item["loginLabel"] == "Anthropic"
    assert datetime.fromisoformat(item["loginExpiresAt"]) == expires_at
    assert item["unreadNotification"] == item["id"]
    assert waiting(client) == {"total": 1, "byApp": {}, "byPage": {}}
    assert client.post(f"/api/notifications/{item['id']}/read").status_code == 204
    assert needs_you(client) == [{**item, "unreadNotification": None}]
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

    assert needs_you(client) == []
    assert waiting(client)["total"] == 0
    notice = await druks_db.get(Notification, item["id"])
    assert notice.resolved_by == account.id
    assert notice.resolved_at
    [resolved] = done(client)["items"]
    assert (resolved["id"], resolved["username"]) == (notice.id, account.username)
    assert (resolved["loginLabel"], resolved["loginExpiresAt"]) == ("Anthropic", None)
    assert datetime.fromisoformat(resolved["doneAt"]) == notice.resolved_at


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
    warnings = {item["loginLabel"]: item for item in needs_you(client)}
    assert set(warnings) == {"Anthropic", "OpenAI"}

    settings = make_settings(tmp_path, providers={"anthropic": {"sign_in": "setup_token"}})
    monkeypatch.setattr("druks.harnesses.providers.get_settings", lambda: settings)
    monkeypatch.setattr(AnthropicProvider, "refresh_catalog", AsyncMock())
    response = client.post(
        "/api/providers/anthropic/sign-in/token", json={"token": "sk-ant-oat01-pasted"}
    )

    assert response.status_code == 200
    assert needs_you(client) == [warnings["OpenAI"]]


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
    assert needs_you(client)[0]["unreadNotification"] == mine.id
    assert client.post(f"/api/notifications/{theirs.id}/read").status_code == 404
    assert client.post(f"/api/notifications/{mine.id}/read").status_code == 204
    assert not needs_you(client)[0]["unreadNotification"]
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
    api.include_router(router)
    async with asgi_client(api) as client:
        items = (await client.get("/api/inbox/needs-you")).json()
        counts = (await client.get("/api/inbox/waiting")).json()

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

    [question] = needs_you(client)
    assert (question["app"], question["question"]) == (None, "Check the order")
    assert waiting(client) == {"total": 1, "byPage": {}, "byApp": {}}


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
    assert [item["run"] for item in needs_you(client)] == [for_me.id]
    assert waiting(client) == {"total": 1, "byPage": {}, "byApp": {"field_notes": 1}}


async def test_a_workflow_question_names_only_its_web_chat_that_the_caller_can_open(
    client, druks_db
):
    operator = await Account.get_or_create(druks_db, "op@example.com")
    other = await Account.get_or_create(druks_db, "another@example.invalid")
    chats = []
    for owner in (operator, operator, operator, operator, other):
        chat = await Conversation.create(druks_db, account_id=owner.id)
        chat.kind = ConversationKind.WORKFLOW
        chats.append(chat)
    web, slack_thread, started_by_a_person, deleted, of_another_person = chats
    slack_thread.source = ConversationSource.SLACK
    started_by_a_person.kind = ConversationKind.DEFAULT
    deleted.deleted_at = Base.utc_now()
    expected = {}
    for chat in (*chats, None):
        run = await seed_run(
            druks_db,
            kind=Summarize.kind,
            state="parked",
            input_gate="review",
            input_request={"presentation": "in_app", "approver": operator.username},
            account_id=chat.account_id if chat else operator.id,
        )
        run.conversation_id = chat.id if chat else None
        expected[run.id] = web.id if chat is web else None
    await druks_db.flush()

    assert {item["run"]: item["conversationId"] for item in needs_you(client)} == expected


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

    [question] = needs_you(client)

    assert (question["conversation"], question["title"]) == (chats[0].id, "Price the renewal?")
    assert waiting(client) == {"total": 1, "byPage": {}, "byApp": {}}

    reply = await chats[0].create_message(druks_db, "Use the annual price.")
    reply.created_at = datetime.now(UTC) + timedelta(minutes=2)
    await druks_db.flush()

    assert needs_you(client) == []
    assert waiting(client) == {"total": 0, "byPage": {}, "byApp": {}}
