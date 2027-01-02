import sys
from contextlib import asynccontextmanager
from datetime import datetime
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote

import druks
import pytest
from conftest import (
    IDENTITY_HEADER,
    InTestModule,
    header_app,
    install_manifests,
    read_installed,
)
from druks.accounts.context import current_account_id
from druks.accounts.dependencies import current_account, current_session_account
from druks.accounts.enums import Role
from druks.accounts.models import Account
from druks.apps import App, loader
from druks.catalog import Catalog
from druks.catalog.models import Release
from druks.core.tasks import apply_schedules
from druks.durable import Run, engine
from druks.durable.constants import TICK_WORKFLOW
from druks.durable.dbos_state import operation_outputs, workflow_status
from druks.durable.models import StepResult
from druks.manifests import spec
from druks.manifests.datastructures import WatchedCard
from druks.manifests.exceptions import WatcherNotConnectedError
from druks.manifests.release_files import ReleaseFiles
from druks.manifests.routes import router
from druks.manifests.runs import RunSteps
from druks.manifests.workflow_body import ManifestWorkflow
from druks.manifests.workflow_map import WorkflowMap
from druks.registry import (
    app_registry,
    event_registry,
    get_event,
    get_workflow,
    service_registry,
)
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service, auth
from druks.services.github.webhooks import PullRequestOpened
from druks.settings import get_settings
from druks.signals import subscribe
from druks.testing import asgi_client, seed_run
from druks.webhooks import WebhookEvent
from fastapi import FastAPI
from sqlalchemy import column, delete, update

SCAN = """\
apiVersion: druks/v1
kind: Workflow
name: osv-scan-deps
description: Scans the dependencies of a repository.
runs:
  onDemand: true
steps:
  - {name: scan, run: "true"}
"""
SWEEP = """\
apiVersion: druks/v1
kind: Workflow
name: nightly-sweep-repos
runs:
  onSchedule: "0 3 * * *"
steps:
  - {name: hello, uses: say-hello-once}
"""
HELLO = """\
apiVersion: druks/v1
kind: Step
name: say-hello-once
run: echo hello
"""
MAILGUN = """\
apiVersion: druks/v1
kind: Service
name: mailgun
host: api.mailgun.net
secrets:
  - {name: api_key, label: API key}
"""
BOUNCES = """\
apiVersion: druks/v1
kind: Watcher
name: mailgun-watch-bounces
watches: mailgun
runs:
  onSchedule: "0 0 1 1 *"
emits:
  name: mailgun.bounced
  label: An email bounces in Mailgun
  fields: [address]
run: |
  async def poll(mailgun, position):
      return position, []
"""
READ_MAIL = """\
apiVersion: druks/v1
kind: Workflow
name: read-new-mail
inputs: [{name: account, type: gmail}]
runs: {onEvent: {gmail.email_received: {}}}
steps: [{name: read, run: "true"}]
"""
LOCAL_MAIL = """\
apiVersion: druks/v1
kind: Watcher
name: local-inbox-arrivals
watches: gmail
access: [gmail.read]
runs: {onSchedule: "0 * * * *"}
emits: {name: gmail.email_received}
run: |
  async def poll(gmail, position):
      return position, []
"""
# The example of the docs of Gmail: the mail that gets the label Billing.
BILLING = """\
apiVersion: druks/v1
kind: Watcher
name: acme-billing-mail
watches: gmail
access: [gmail.read]
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: acme.billing_mail_received
  fields: [sender, subject]
run: |
  async def poll(gmail, position, label):
      label_id = await gmail.get_label_id(label)
      position, changes = await gmail.list_changes(position, kind="labelAdded", label=label)
      # Gmail also lists each other label that such a mail gets, such as a star.
      ids = [change["message"]["id"] for change in changes if label_id in change["labelIds"]]
      # The event takes no body, so Gmail sends the headers alone.
      mails = [
          await gmail.get_message(message_id, has_body=False)
          for message_id in dict.fromkeys(ids)
      ]
      return position, [mail for mail in mails if mail]
with:
  label: Billing
"""
MAIL_DESK = """\
apiVersion: druks/v1
kind: App
name: mail_desk
records:
  - name: Mail
    fields:
      - {name: sender, type: text, key: true}
      - {name: reader, type: user}
    saves:
      onEvent:
        gmail.email_received: {}
"""
GMAIL_WATCHERS = Path(druks.__file__).parent / "services" / "gmail" / "watchers"
ADMIN = {IDENTITY_HEADER: "admin@example.com"}


@asynccontextmanager
async def read_page_as(account):
    """A client of the Workflows page and of its writes, called by ``account``."""
    api = FastAPI()
    api.include_router(router)
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: account
    api.dependency_overrides[current_session_account] = lambda: account
    token = current_account_id.set(account.id)
    try:
        async with asgi_client(api) as client:
            yield client
    finally:
        current_account_id.reset(token)


@pytest.fixture
def mailgun(declared_services):
    """Mailgun as a service of Python whose card makes the client that a watcher polls."""

    class Mailgun(Service):
        class Authentication(auth.Authentication):
            api_key = auth.ApiKey()

        @classmethod
        async def get_client(cls):
            return SimpleNamespace()


async def save_file(client, name, text):
    address = f"/api/workflows/files/{name}"
    opened = (await client.get(address, headers=ADMIN)).json()
    body = {"text": text, "changedAt": opened.get("changedAt", "2026-01-01T00:00:00Z")}
    return await client.put(address, json=body, headers=ADMIN)


async def test_an_admin_sees_each_workflow_of_the_folder_with_its_state(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)
    (manifests / "nightly-sweep-repos.yaml").write_text(SWEEP)
    (manifests / "say-hello-once.yaml").write_text(HELLO)
    (manifests / "weekly-count-repos.yaml").write_text(
        SCAN.replace("osv-scan-deps", "weekly-count-repos")
    )
    loader.load_installed_apps()
    (manifests / "osv-scan-deps.yaml").write_text(f"# A comment changes no run.\n{SCAN}")
    (manifests / "say-hello-once.yaml").write_text(HELLO.replace("echo hello", "echo bye"))
    (manifests / "weekly-count-repos.yaml").unlink()
    (manifests / "daily#read.yaml").write_text(SCAN.replace("osv-scan-deps", "daily-read-mail"))
    (manifests / "half-a-file.yaml").write_text("kind: Workflow\nname: half-a-file\n")
    (manifests / "no-yaml.yaml").write_text("kind: Workflow\nsteps: [\n")
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        listed = (await client.get("/api/workflows")).json()

    assert [
        (row["file"], row["state"], row["manifest"]["name"], row["schedule"])
        for row in listed["workflows"]
    ] == [
        ("daily#read.yaml", "new", "daily-read-mail", None),
        ("nightly-sweep-repos.yaml", "changed", "nightly-sweep-repos", "0 3 * * *"),
        ("osv-scan-deps.yaml", "loaded", "osv-scan-deps", None),
        (None, "removed", "weekly-count-repos", None),
    ]


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (SCAN.replace("steps:", "stops:"), "stops: The format has no key 'stops' here."),
        (f"{SCAN}when: 2026-13-01\n", "month must be in 1..12"),
    ],
)
async def test_an_invalid_file_keeps_the_workflow_that_druks_runs(
    manifests, druks_db, text, problem
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)
    loader.load_installed_apps()
    (manifests / "osv-scan-deps.yaml").write_text(text)
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        listed = (await client.get("/api/workflows")).json()

    [row] = listed["workflows"]
    assert (row["file"], row["state"], row["manifest"]["name"]) == (
        "osv-scan-deps.yaml",
        "changed",
        "osv-scan-deps",
    )
    assert any(line.startswith(problem) for line in row["problems"])


async def test_an_installed_file_shows_the_problem_that_its_install_kept(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)
    (manifests / "say-hello-once.yaml").write_text(
        HELLO.replace("Step", "Workflow").replace(
            "run: echo hello",
            'runs: {onDemand: true}\nsteps: [{name: hello, run: "true"}]',
        )
    )
    loader.load_installed_apps()
    await install_manifests(manifests)
    problem = "steps.0.secrets: Druks has no service 'acme'."
    await druks_db.execute(update(Release).values(problems={"say-hello-once.yaml": [problem]}))
    await druks_db.commit()

    async with read_page_as(admin) as client:
        rows = (await client.get("/api/workflows")).json()["workflows"]
        page = (await client.get("/api/workflows/say-hello-once")).json()

    assert [(row["file"], row["state"], row["problems"]) for row in rows] == [
        ("osv-scan-deps.yaml", "loaded", []),
        ("say-hello-once.yaml", "loaded", [problem]),
    ]
    assert page["problems"] == [problem]


async def test_updates_show_each_problem_until_the_file_is_valid(manifests, tmp_path, druks_db):
    file = manifests / "scan.yaml"
    file.write_text(SCAN.replace("steps:", "stops:"))
    step = manifests / "half-a-step.yaml"
    step.write_text("kind: Step\nname: half-a-step\n")
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        items = (await client.get("/api/inbox/updates", headers=ADMIN)).json()
        by_file = {item["file"]: item for item in items}
        assert by_file[step.name]["kind"] == "Step"
        item = by_file[file.name]
        assert item["kind"] == "Workflow"
        assert any("stops" in problem for problem in item["problems"])
        file.write_text(SCAN)
        step.unlink()
        await install_manifests(manifests)
        assert (await client.get("/api/inbox/updates", headers=ADMIN)).json() == []


async def test_only_admins_see_an_idle_watcher_until_a_workflow_takes_its_event(
    manifests, mailgun, tmp_path, druks_db
):
    (manifests / "watch.yaml").write_text(BOUNCES)
    member = {IDENTITY_HEADER: "member@example.com"}
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        [item] = (await client.get("/api/inbox/updates", headers=ADMIN)).json()
        assert (item["file"], item["kind"], item["problems"]) == ("watch.yaml", "Watcher", [])
        (manifests / "watch.yaml").write_text(BOUNCES + "stops: 1\n")
        await install_manifests(manifests)
        [item] = (await client.get("/api/inbox/updates", headers=ADMIN)).json()
        assert item["problems"]
        (manifests / "watch.yaml").write_text(BOUNCES)
        await install_manifests(manifests)
        assert (await client.get("/api/inbox/updates", headers=member)).json() == []

        (manifests / "scan.yaml").write_text(
            SCAN.replace("onDemand: true", "onEvent: {mailgun.bounced: {}}")
        )
        await install_manifests(manifests)
        assert (await client.get("/api/inbox/updates", headers=ADMIN)).json() == []


async def test_updates_offer_the_revoked_sign_in_that_the_workflow_used(
    manifests, declared_services, tmp_path, druks_db, monkeypatch
):
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    loader.register_enabled_services({"gmail"})
    (manifests / "scan.yaml").write_text(
        SCAN.replace("steps:", "inputs: [{name: mailbox, type: gmail}]\nsteps:")
    )
    loader.load_installed_apps()
    admin = await Account.get_or_create(druks_db, ADMIN[IDENTITY_HEADER])
    login = await VaultSecret.connect(
        druks_db, Audience.service("gmail"), account_id=admin.id, refresh_token="token", scopes=[]
    )
    await login.revoke("invalid_grant")
    await seed_run(
        druks_db,
        kind="osv-scan-deps",
        account_id=admin.id,
        state="failed",
        input={"mailbox": login.id},
    )
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        [item] = (await client.get("/api/inbox/updates", headers=ADMIN)).json()
    assert item["reconnect"] == {"slug": "gmail", "title": "Gmail"}


async def test_each_event_of_a_webhook_or_a_watcher_has_its_label(
    manifests, mailgun, druks_db, monkeypatch
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    monkeypatch.setitem(event_registry, PullRequestOpened.name, PullRequestOpened)
    # Nothing takes the event, and a new workflow can name it.
    (manifests / "mailgun-watch-bounces.yaml").write_text(BOUNCES)
    loader.load_installed_apps()
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        labels = (await client.get("/api/workflows/events")).json()

    # The editor lists the events of a service in the order of the steps of the work.
    of_github = [name for name in labels if name.startswith("github.")]
    assert of_github[0] == "github.pr_opened" and of_github[-1] == "github.repo_pushed"
    assert labels["github.pr_opened"]["label"] == "A pull request opens in GitHub"
    assert not labels["github.pr_opened"]["schedule"]
    assert labels["mailgun.bounced"] == {
        "label": "An email bounces in Mailgun",
        "service": "Mailgun",
        "inputs": [{"name": "address", "type": "markdown", "many": False, "optional": True}],
        "signIn": None,
        "schedule": "0 0 1 1 *",
        "watcher": {
            "name": "mailgun-watch-bounces",
            "file": "mailgun-watch-bounces.yaml",
            "isEditable": True,
        },
    }


@pytest.mark.parametrize(
    ("slug", "event", "watcher"),
    [
        ("gmail", "gmail.email_received", "gmail-new-emails"),
        ("google_drive", "google_drive.file_created", "google-drive-new-files"),
    ],
)
async def test_the_editor_offers_an_enabled_service_event_before_the_first_file_or_sign_in(
    manifests, declared_services, druks_db, monkeypatch, slug, event, watcher
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    manifests.rmdir()
    for module in (f"druks.services.{slug}", f"druks.services.{slug}.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    services = get_settings().services
    monkeypatch.setitem(services, slug, {"enabled": True})
    loader.load_installed_apps()
    await install_manifests(manifests)

    assert get_event(event)
    async with read_page_as(admin) as client:
        events = (await client.get("/api/workflows/events")).json()
        parts = (await client.get("/api/workflows/map")).json()
        assert events[event]["signIn"]["slug"] == slug
        assert events[event]["watcher"] == {"name": watcher, "file": None, "isEditable": False}
        assert f"Watcher:{watcher}" not in parts
        assert f"Service:{slug}" not in parts

        monkeypatch.setitem(services, slug, {"enabled": False})
        loader.load_installed_apps()
        await install_manifests(manifests)
        assert event not in (await client.get("/api/workflows/events")).json()


async def test_a_local_watcher_replaces_the_watcher_of_the_service_for_the_same_event(
    manifests, declared_services, druks_db, monkeypatch
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    loader.register_enabled_services({"gmail"})
    (manifests / "mail.yaml").write_text(READ_MAIL)
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        parts = (await client.get("/api/workflows/map")).json()
        assert not parts["Watcher:gmail-new-emails"]["file"]
        (manifests / "local.yaml").write_text(LOCAL_MAIL)
        await install_manifests(manifests)
        events = (await client.get("/api/workflows/events")).json()
        parts = (await client.get("/api/workflows/map")).json()

    assert events["gmail.email_received"]["schedule"] == "0 * * * *"
    assert events["gmail.email_received"]["watcher"] == {
        "name": "local-inbox-arrivals",
        "file": "local.yaml",
        "isEditable": True,
    }
    assert "Watcher:gmail-new-emails" not in parts
    assert parts["Watcher:local-inbox-arrivals"]["file"] == "local.yaml"


@pytest.mark.parametrize("name", ["gmail-new-emails", "local-inbox-arrivals"])
async def test_a_broken_copy_of_a_watcher_keeps_the_place_of_the_watcher(
    manifests, declared_services, druks_db, monkeypatch, tmp_path, name
):
    await Account.get_or_create(druks_db, "admin@example.com")
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    api = header_app(tmp_path, services={"gmail": {"enabled": True}})
    (manifests / "mail.yaml").write_text(READ_MAIL)
    copy = manifests / "local.yaml"
    copy.write_text(LOCAL_MAIL.replace("local-inbox-arrivals", name))
    loader.load_installed_apps()
    await install_manifests(manifests)
    copy.write_text(copy.read_text().replace("emits:", "emit:"))
    await install_manifests(manifests)

    async with asgi_client(api) as client:
        rows = (await client.get("/api/workflows/watchers", headers=ADMIN)).json()

    [row] = [row for row in rows if row["service"] == "Gmail"]
    assert (row["name"], row["file"], row["state"]) == (name, "local.yaml", "changed")
    assert row["problems"]


async def seed_tick(session, kind, position, *polls):
    """Write one tick of a watcher as DBOS records it, with its polls as its children."""
    tick = f"{kind}-tick-{position}"
    await session.execute(
        workflow_status.insert().values(
            workflow_uuid=tick, schedule_name=kind, status="SUCCESS", created_at=position
        )
    )
    await session.execute(
        update(workflow_status)
        .where(workflow_status.c.workflow_uuid.in_([poll.id for poll in polls]))
        .values(parent_workflow_id=tick)
    )


async def test_a_failed_poll_stays_until_the_same_sign_in_succeeds(
    manifests, declared_services, druks_db, monkeypatch, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    api = header_app(tmp_path, services={"gmail": {"enabled": True}})
    (manifests / "desk.yaml").write_text(MAIL_DESK)
    loader.load_installed_apps()
    gmail = service_registry.get("gmail")
    first = Connection(gmail, VaultSecret(id="first", identity={}))
    second = Connection(gmail, VaultSecret(id="second", identity={}))
    # The watcher polls this sign-in no more, so its failure leaves with its tick.
    deleted = Connection(gmail, VaultSecret(id="deleted", identity={}))
    kind = "gmail-new-emails"
    await seed_tick(
        druks_db, kind, 1, await seed_run(druks_db, kind=kind, subject=deleted, state="failed")
    )
    failed = await seed_run(druks_db, kind=kind, subject=first, state="failed")
    failed.failure_code = WatcherNotConnectedError.code
    await seed_tick(
        druks_db,
        kind,
        2,
        failed,
        await seed_run(druks_db, kind=kind, subject=second, state="finished"),
    )
    await druks_db.refresh(failed, ["updated_at"])
    # A tick that polls nothing takes no result away.
    for position in (3, 4):
        await seed_tick(druks_db, kind, position)
    await install_manifests(manifests)

    async with asgi_client(api) as client:
        rows = (await client.get("/api/workflows/watchers", headers=ADMIN)).json()
        watcher = next(row for row in rows if row["name"] == kind)
        assert not watcher["file"]
        assert watcher["targets"] == [{"kind": "App", "name": "mail_desk", "label": "Mails"}]
        poll = watcher["latestPoll"]
        assert poll["isFailed"] and poll["failureCode"] == "service_not_connected"
        assert datetime.fromisoformat(poll["updatedAt"]) == failed.updated_at

        await seed_tick(
            druks_db, kind, 5, await seed_run(druks_db, kind=kind, subject=first, state="finished")
        )
        rows = (await client.get("/api/workflows/watchers", headers=ADMIN)).json()
        latest = next(row["latestPoll"] for row in rows if row["name"] == kind)
        assert not latest["isFailed"] and not latest["failure"]


async def test_only_admins_pause_and_resume_a_watcher_and_see_who_paused_it(
    manifests, mailgun, druks_db, monkeypatch, tmp_path
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    other = await Account.get_or_create(druks_db, "other@example.com")
    await other.set_role(Role.ADMIN)
    member = await Account.get_or_create(druks_db, "member@example.com")
    api = header_app(tmp_path)
    (manifests / "watch.yaml").write_text(BOUNCES)
    (manifests / "idle.yaml").write_text(
        BOUNCES.replace("watch-bounces", "watch-returns").replace("bounced", "returned")
    )
    (manifests / "notify.yaml").write_text(
        SCAN.replace("osv-scan-deps", "notify-the-sender").replace(
            "onDemand: true", "onEvent: {mailgun.bounced: {}}"
        )
    )
    monkeypatch.setattr(engine, "_task_schedules", [])
    loader.load_installed_apps()
    kind = "mailgun-watch-bounces"
    await seed_tick(
        druks_db,
        kind,
        1,
        await seed_run(
            druks_db,
            kind=kind,
            subject=WatchedCard(id="mailgun"),
            state="finished",
            account_id=admin.id,
        ),
    )
    schedule = {
        "schedule_name": kind,
        "workflow_name": TICK_WORKFLOW,
        "context": {"kind": kind},
        "schedule": "0 0 1 1 *",
        "cron_timezone": get_settings().timezone,
    }
    monkeypatch.setattr("druks.durable.engine.list_schedules", AsyncMock(return_value=[schedule]))
    monkeypatch.setattr("druks.durable.engine.pause_schedule", AsyncMock())
    monkeypatch.setattr("druks.durable.engine.resume_schedule", AsyncMock())

    async def work_off_the_queue() -> None:
        """Apply the schedules once for each task that web queued, as the worker does."""
        queued = await druks_db.execute(
            delete(workflow_status)
            .where(column("name") == apply_schedules.name)
            .returning(workflow_status.c.workflow_uuid)
        )
        for _ in queued.all():
            with monkeypatch.context() as worker:
                worker.setattr(engine, "_initialized", True)
                worker.setattr(engine, "get_dbos_client", lambda: AsyncMock())
                await apply_schedules._function()

    settings = "/api/settings/apps"
    pause = {"workflowSettings": {kind: {"schedule_enabled": False}}}
    resume = {"workflowSettings": {kind: {"schedule_enabled": True}}}
    await install_manifests(manifests)

    async with asgi_client(api) as client:
        headers = {IDENTITY_HEADER: member.username}
        assert (await client.get("/api/workflows/watchers", headers=headers)).status_code == 403
        assert (await client.patch(settings, json=pause, headers=headers)).status_code == 403

        assert (await client.patch(settings, json=pause, headers=ADMIN)).status_code == 200
        engine.pause_schedule.assert_not_awaited()
        await work_off_the_queue()
        engine.pause_schedule.assert_awaited_once_with(kind)
        rows = (
            await client.get("/api/workflows/watchers", headers={IDENTITY_HEADER: other.username})
        ).json()
        paused = next(row for row in rows if row["name"] == kind)
        assert paused["isPaused"] and not paused["nextPollAt"]
        assert paused["pausedBy"] == admin.username and paused["pausedAt"]
        idle = next(row for row in rows if row["file"] == "idle.yaml")
        assert idle["state"] == "new" and not idle["targets"] and not idle["nextPollAt"]

        assert (await client.patch(settings, json=resume, headers=ADMIN)).status_code == 200
        await work_off_the_queue()
        engine.resume_schedule.assert_awaited_once_with(kind)
        rows = (await client.get("/api/workflows/watchers", headers=ADMIN)).json()
        active = next(row for row in rows if row["name"] == kind)
        assert active["file"] == "watch.yaml" and active["service"] == "Mailgun"
        assert active["state"] == "loaded"
        assert active["schedule"] == schedule["schedule"] and active["nextPollAt"]
        assert not active["isPaused"] and not active["pausedBy"] and not active["pausedAt"]
        assert not active["latestPoll"]["isFailed"]
        assert active["targets"] == [
            {"kind": "Workflow", "name": "notify-the-sender", "label": None}
        ]

        (manifests / "watch.yaml").write_text(BOUNCES.replace("onSchedule", "onTime"))
        await install_manifests(manifests)
        rows = (await client.get("/api/workflows/watchers", headers=ADMIN)).json()
        refused = next(row for row in rows if row["name"] == kind)
        assert (refused["state"], refused["file"]) == ("changed", "watch.yaml")
        assert refused["problems"] and refused["nextPollAt"]

        # Druks polls until its next start, so an admin can still pause the watcher.
        (manifests / "watch.yaml").unlink()
        await install_manifests(manifests)
        rows = (await client.get("/api/workflows/watchers", headers=ADMIN)).json()
        removed = next(row for row in rows if row["name"] == kind)
        assert (removed["state"], removed["file"]) == ("removed", None)
        assert removed["nextPollAt"]


async def test_an_admin_reads_the_watcher_of_a_service_by_its_name_while_druks_lists_it(
    manifests, declared_services, druks_db, monkeypatch, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    loader.register_enabled_services({"gmail"})
    [service_file] = GMAIL_WATCHERS.glob("*.yaml")
    address = "/api/workflows/watchers/gmail-new-emails"
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        read = await client.get(address, headers=ADMIN)
        # A browser cannot read the file of a service by its file name or by its path.
        answers = [
            await client.get(f"/api/workflows/watchers/{name}", headers=ADMIN)
            for name in (service_file.name, quote(str(service_file), safe=""))
        ]
        answers.append(await client.get(f"/api/workflows/files/{service_file.name}", headers=ADMIN))
        (manifests / "local.yaml").write_text(
            BILLING.replace("acme-billing-mail", "gmail-new-emails")
        )
        await install_manifests(manifests)
        answers.append(await client.get(address, headers=ADMIN))
        (manifests / "local.yaml").unlink()
        monkeypatch.setitem(get_settings().services, "gmail", {"enabled": False})
        await install_manifests(manifests)
        answers.append(await client.get(address, headers=ADMIN))

    assert (read.status_code, read.json()["text"]) == (200, service_file.read_text())
    assert (read.json()["kind"], read.json()["name"]) == ("Watcher", "gmail-new-emails")
    assert [answer.status_code for answer in answers] == [404] * 5


async def test_the_check_names_the_watcher_of_a_service_that_a_new_watcher_replaces(
    manifests, declared_services, druks_db, monkeypatch
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    loader.register_enabled_services({"gmail"})

    async with read_page_as(admin) as client:
        checks = {}
        for name in ("acme-billing-mail", "gmail-new-emails"):
            for event in ("acme.billing_mail_received", "gmail.email_received"):
                text = BILLING.replace("acme-billing-mail", name)
                text = text.replace("acme.billing_mail_received", event)
                checked = (
                    await client.post("/api/workflows/files/check", json={"text": text})
                ).json()
                checks[name, event] = (checked["problems"], checked["replacedWatchers"])

    assert checks == {
        ("acme-billing-mail", "acme.billing_mail_received"): ([], []),
        ("acme-billing-mail", "gmail.email_received"): ([], ["gmail-new-emails"]),
        ("gmail-new-emails", "acme.billing_mail_received"): ([], ["gmail-new-emails"]),
        ("gmail-new-emails", "gmail.email_received"): ([], ["gmail-new-emails"]),
    }


async def test_a_watcher_with_run_passes_the_check_and_no_save_installs_it(
    manifests, declared_services, druks_db, monkeypatch, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    loader.register_enabled_services({"gmail"})
    [service_file] = GMAIL_WATCHERS.glob("*.yaml")
    service_bytes = service_file.read_bytes()
    marker = tmp_path / "ran"
    head = BILLING.partition("run:")[0]
    runs = [
        BILLING,
        # The top level of the code runs at each poll, and the check runs none of it.
        f"{head}run: |\n  open({str(marker)!r}, 'w').close()\n\n\n"
        "  async def poll(gmail, position):\n      return position, []\n",
        # The package is on the server only.
        f"{head}run: from acme_orders.watchers import poll\n",
    ]

    async with asgi_client(header_app(tmp_path)) as client:
        for text in runs:
            checked = await client.post(
                "/api/workflows/files/check", json={"text": text}, headers=ADMIN
            )
            refused = await client.post("/api/workflows/files", json={"text": text}, headers=ADMIN)
            assert checked.json()["problems"] == []
            assert (refused.status_code, refused.json()["detail"]) == (
                422,
                "run: Druks cannot save a watcher with 'run' here. Write the watcher with "
                "'call', or install it on the server.",
            )

    assert not marker.exists()
    assert await read_installed() == {}
    assert service_file.read_bytes() == service_bytes


async def test_a_copy_that_calls_the_client_saves_as_a_new_file_and_leaves_the_file_of_the_service(
    manifests, declared_services, druks_db, monkeypatch, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    loader.register_enabled_services({"gmail"})
    [service_file] = GMAIL_WATCHERS.glob("*.yaml")
    service_bytes = service_file.read_bytes()
    # The copy keeps the name and the event of the watcher of the service, so it replaces it.
    copy = service_file.read_text()
    renamed = copy.replace("gmail-new-emails", "acme-billing-mail")
    renamed = renamed.replace("gmail.email_received", "acme.billing_mail_received")

    async with asgi_client(header_app(tmp_path)) as client:
        saved = await client.post("/api/workflows/files", json={"text": copy}, headers=ADMIN)
        # The saved copy emits the event now, so a second watcher cannot.
        taken = renamed.replace("acme.billing_mail_received", "gmail.email_received")
        refused = await client.post("/api/workflows/files", json={"text": taken}, headers=ADMIN)
        beside = await client.post("/api/workflows/files", json={"text": renamed}, headers=ADMIN)

    assert (saved.status_code, saved.json()) == (
        201,
        {"file": "gmail-new-emails.yaml", "earlierRuns": 0},
    )
    assert (refused.status_code, refused.json()["detail"]) == (
        422,
        "emits.name: The Watcher file 'gmail-new-emails' emits the event "
        "'gmail.email_received' too. Give the event of this watcher another name.",
    )
    assert (beside.status_code, beside.json()["file"]) == (201, "acme-billing-mail.yaml")
    assert await read_installed() == {
        "gmail-new-emails.yaml": copy,
        "acme-billing-mail.yaml": renamed,
    }
    assert service_file.read_bytes() == service_bytes


async def test_a_save_refuses_a_copy_that_takes_away_the_event_that_an_app_saves(
    manifests, declared_services, druks_db, monkeypatch, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    for module in ("druks.services.gmail", "druks.services.gmail.services"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    monkeypatch.setitem(get_settings().services, "gmail", {"enabled": True})
    (manifests / "mail-desk.yaml").write_text(MAIL_DESK)
    # Druks runs the watcher of the service, so its event is in the registry.
    loader.load_installed_apps()
    # The copy takes the name of the watcher of the service and emits another event, so after the
    # next start no watcher emits the event that the app saves.
    copy = BILLING.replace("acme-billing-mail", "gmail-new-emails").partition("run:")[0]
    copy += "call: gmail.list_new_messages\nwith: {label: Billing}\n"
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        refused = await client.post("/api/workflows/files", json={"text": copy}, headers=ADMIN)

    assert refused.status_code == 422
    assert "'gmail.email_received' names no event" in refused.json()["detail"]
    assert list(await read_installed()) == ["mail-desk.yaml"]


async def test_an_event_lists_the_values_that_an_input_takes_and_its_sign_in(
    manifests, declared_services, druks_db, monkeypatch
):
    class Counted(WebhookEvent):
        tags: list[str]
        count: int
        total: float | None
        title: str
        body: dict
        number: int | str

    class Postbox(Service):
        host = "postbox.example.com"

        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://postbox.example.com/auth",
                token_endpoint="https://postbox.example.com/token",
                identity_endpoint="https://postbox.example.com/me",
                identity_key="email",
                access={"read": ("mail.read",), "send": ("mail.send",)},
            )

    admin = await Account.get_or_create(druks_db, "admin@example.com")
    monkeypatch.setitem(event_registry, "items.counted", Counted)
    watcher = BOUNCES.replace("mailgun", "postbox")
    watcher = watcher.replace("runs:", "access: [postbox.read]\nruns:")
    (manifests / "watch.yaml").write_text(watcher)
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        events = (await client.get("/api/workflows/events")).json()

    assert events["items.counted"]["inputs"] == [
        {"name": "tags", "type": "text", "many": True, "optional": True},
        {"name": "count", "type": "number", "many": False, "optional": True},
        {"name": "total", "type": "number", "many": False, "optional": True},
        {"name": "title", "type": "markdown", "many": False, "optional": True},
    ]
    assert events["postbox.bounced"]["signIn"] == {"slug": "postbox", "access": ["read", "send"]}


async def test_the_map_links_a_workflow_to_its_step_and_watcher(manifests, mailgun, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "watch.yaml").write_text(BOUNCES)
    (manifests / "step.yaml").write_text(
        HELLO + "outputs: [{name: names, type: text, many: true}]\n"
    )
    (manifests / "sweep.yaml").write_text(
        SWEEP.replace('onSchedule: "0 3 * * *"', "onEvent: {mailgun.bounced: {}}")
        + "outputs: [{name: names}]\n"
    )
    loader.load_installed_apps()
    await seed_run(druks_db, kind="nightly-sweep-repos", account_id=admin.id)
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        parts = (await client.get("/api/workflows/map")).json()

    workflow = parts["Workflow:nightly-sweep-repos"]
    assert (
        workflow["outputs"]
        == parts["Step:say-hello-once"]["outputs"]
        == [{"name": "names", "type": "text", "many": True, "optional": False}]
    )
    assert workflow["live"] == 1
    assert workflow["uses"] == ["Step:say-hello-once", "Watcher:mailgun-watch-bounces"]
    assert workflow["workflows"][0]["steps"] == {"hello": "Step:say-hello-once"}
    watcher = parts["Watcher:mailgun-watch-bounces"]
    assert not watcher["isIdle"]
    assert watcher["uses"] == ["Service:mailgun"]
    assert watcher["schedule"] and watcher["timezone"]
    assert workflow["workflows"][0]["label"] == "Nightly sweep repos"


def test_a_workflow_class_gives_the_file_that_declares_it(manifests, mailgun):
    (manifests / "watch.yaml").write_text(BOUNCES)
    (manifests / "step.yaml").write_text(HELLO)
    (manifests / "sweep.yaml").write_text(
        SWEEP.replace('onSchedule: "0 3 * * *"', "onEvent: {mailgun.bounced: {}}")
    )
    loader.load_installed_apps()

    workflow, watcher = get_workflow("nightly-sweep-repos"), get_workflow("mailgun-watch-bounces")
    assert workflow.get_declaration() is workflow.manifest
    assert watcher.get_declaration() is watcher.watcher
    assert (workflow.manifest.kind, watcher.watcher.kind) == ("Workflow", "Watcher")
    # A class of Python has no file.
    assert not get_workflow("software_factory.build").get_declaration()


async def test_the_map_links_a_workflow_to_the_service_whose_client_a_step_calls(
    manifests, declared_services, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    # No app of the suite uses Postiz, and a card of Postiz needs no sign-in.
    service_registry.register(import_module("druks.services.postiz").Postiz)
    (manifests / "publish.yaml").write_text(
        SCAN.replace("osv-scan-deps", "publish-a-post").replace(
            '{name: scan, run: "true"}',
            "{name: publish, call: postiz.create_post, with: {post: {type: now, posts: []}}}",
        )
    )
    loader.load_installed_apps()
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        parts = (await client.get("/api/workflows/map")).json()

    assert parts["Workflow:publish-a-post"]["uses"] == ["Service:postiz"]


async def read_map(session, account):
    """The parts of the map, as ``account`` sees it."""
    catalog = await Catalog.current(session)
    files = await ReleaseFiles.check_all(session, catalog)
    return await WorkflowMap(files, catalog).list_parts(session, account)


async def test_the_map_keeps_the_labels_of_a_scheduled_record_and_its_time(
    manifests, declared_services, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "invoices.yaml").write_text(
        """\
apiVersion: druks/v1
kind: App
name: invoices
records:
  - name: Bill
    label: Invoice
    fields:
      - {name: reference, type: text, key: true}
      - {name: due, type: time, label: Payment date, editable: true}
workflows:
  - name: remind
    record: Bill
    runs: {onSchedule: due}
    steps: [{name: review, ask: [reference]}]
"""
    )
    loader.load_installed_apps()
    await install_manifests(manifests)
    parts = await read_map(druks_db, admin)
    [workflow] = parts["App:invoices"].workflows
    assert workflow.record_labels == {"Bill": "Invoice"}
    assert workflow.schedule_label == "Payment date"


async def test_the_map_links_an_app_to_the_watcher_whose_event_its_subscriber_takes(
    manifests, mailgun, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    # Python keeps the subscribers of each test, so these two events are in no other test.
    (manifests / "watch.yaml").write_text(
        BOUNCES.replace("watch-bounces", "watch-opens").replace("bounced", "opened")
    )
    (manifests / "idle.yaml").write_text(
        BOUNCES.replace("watch-bounces", "watch-clicks").replace("bounced", "clicked")
    )
    loader.load_installed_apps()

    class Reports(InTestModule, App):
        name = "reports"
        package = __name__

    app_registry.register(Reports)

    @subscribe("mailgun.opened")
    async def count_opened(address):
        return

    await install_manifests(manifests)
    parts = await read_map(druks_db, admin)

    assert parts["App:reports"].uses == ["Watcher:mailgun-watch-opens"]
    assert not parts["Watcher:mailgun-watch-opens"].is_idle
    assert parts["Watcher:mailgun-watch-clicks"].is_idle


async def test_the_page_of_a_workflow_has_its_start_form_or_its_next_runs(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)
    (manifests / "nightly-sweep-repos.yaml").write_text(SWEEP)
    (manifests / "say-hello-once.yaml").write_text(HELLO)
    loader.load_installed_apps()
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        scan = (await client.get("/api/workflows/osv-scan-deps")).json()
        sweep = (await client.get("/api/workflows/nightly-sweep-repos")).json()
    async with read_page_as(member) as client:
        listed = (await client.get("/api/workflows")).json()

    assert ([block["block"] for block in scan["start"]["blocks"]], scan["nextRuns"]) == (
        ["form"],
        [],
    )
    assert (sweep["start"], len(sweep["nextRuns"])) == (None, 3)
    # The schedule of a workflow runs in the installation timezone.
    assert sweep["timezone"] == get_settings().timezone
    # A member sees only the workflows that it can start.
    assert [row["manifest"]["name"] for row in listed["workflows"]] == ["osv-scan-deps"]


async def test_the_page_of_a_workflow_gives_the_first_input_of_each_run_that_has_one(
    manifests, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(
        SCAN.replace("steps:", "inputs:\n  - {name: depth, type: number}\nsteps:")
    )
    loader.load_installed_apps()
    member = await Account.get_or_create(druks_db, "member@example.com")
    started, other, _ = [
        await seed_run(
            druks_db, kind="osv-scan-deps", account_id=account.id, state="finished", input=given
        )
        for account, given in (
            (admin, {"depth": 3, "__account_id__": admin.id}),
            (member, {"depth": 6, "__account_id__": member.id}),
            # A cron started this run, with no input.
            (member, None),
        )
    ]
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        page = (await client.get("/api/workflows/osv-scan-deps")).json()

    assert page["runCount"] == 3
    assert page["questions"] == []
    assert page["inputs"] == {started.id: 3, other.id: 6}
    assert page["lastInputs"] == {"depth": 3}


async def test_a_workflow_form_keeps_granted_accounts_from_the_last_run(
    manifests, declared_services, druks_db
):
    service_registry.register(import_module("druks.services.instagram").Instagram)
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(
        SCAN.replace("steps:", "inputs:\n  - {name: profiles, type: instagram, many: true}\nsteps:")
    )
    loader.load_installed_apps()
    inputs = {"profiles": ["201", "202"]}
    await seed_run(
        druks_db, kind="osv-scan-deps", account_id=admin.id, state="finished", input=inputs
    )
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        page = (await client.get("/api/workflows/osv-scan-deps")).json()

    assert page["lastInputs"] == inputs
    assert page["signIns"] == {}


async def test_the_page_says_what_started_each_run_that_no_person_started(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "sweep.yaml").write_text(SWEEP)
    (manifests / "step.yaml").write_text(HELLO)
    loader.load_installed_apps()
    name = "nightly-sweep-repos"
    pushed = {"attributes": {"started_by": "webhook"}}
    facts = {
        # A retry copies the attributes of the run.
        "retry": pushed | {"forked_from": "push"},
        f"sched-{name}-2026-12-22T03:00:00+00:00": {"schedule_name": name},
        f"sched-{name}-trigger-2026-12-22T09:00:00+00:00": {"schedule_name": name},
        "push": pushed,
    }
    for run_id, values in facts.items():
        await seed_run(druks_db, kind=name, run_id=run_id, account_id=admin.id, state="finished")
        await druks_db.execute(
            update(workflow_status).where(workflow_status.c.workflow_uuid == run_id).values(values)
        )
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        page = (await client.get(f"/api/workflows/{name}")).json()

    started_by = {run["id"]: run["startedBy"] for run in page["runs"]}
    assert list(map(started_by.get, facts)) == [None, "schedule", None, "webhook"]
    own_runs = await Run.list_latest_started_by(druks_db, [name], admin)
    assert own_runs[name].id == "retry"


async def test_the_page_of_a_workflow_pages_back_to_its_oldest_run(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)
    loader.load_installed_apps()
    runs = [
        await seed_run(druks_db, kind="osv-scan-deps", account_id=admin.id, state="finished")
        for _ in range(23)
    ]
    newest_first = [run.id for run in reversed(runs)]
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        page = (await client.get("/api/workflows/osv-scan-deps")).json()
        listed = [run["id"] for run in page["runs"]]
        cursor = page["nextCursor"]
        while cursor:
            older = (
                await client.get("/api/workflows/osv-scan-deps/runs", params={"before": cursor})
            ).json()
            listed += [run["id"] for run in older["runs"]]
            assert set(older["costs"]) <= {run["id"] for run in older["runs"]}
            cursor = older["nextCursor"]

    assert listed == newest_first
    assert (len(page["runs"]), page["nextCursor"]) == (10, newest_first[9])


async def test_the_page_gives_the_first_line_of_the_first_text_of_a_finished_run(
    manifests, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(
        SCAN.replace(
            'run: "true"}',
            'run: "true", outputs: [{name: links, type: text, many: true}, '
            "{name: report, type: markdown}]}\noutputs: [{name: links}, {name: report}]",
        )
    )
    loader.load_installed_apps()
    output = {"links": ["https://example.com"], "report": "# Two old packages\n\nRaise both."}
    run = await seed_run(
        druks_db, kind="osv-scan-deps", account_id=admin.id, state="finished", result=output
    )
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        page = (await client.get("/api/workflows/osv-scan-deps")).json()

    assert page["results"] == {run.id: "Two old packages"}


@pytest.mark.parametrize(
    "giver",
    [
        HELLO + "outputs: [{name: greeting, type: text}]\n",
        HELLO.replace("kind: Step", "kind: Workflow").replace(
            "run: echo hello",
            "steps:\n"
            '  - {name: say, run: "true", outputs: [{name: greeting, type: text}]}\n'
            "outputs: [{name: greeting}]",
        ),
    ],
    ids=["step_file", "workflow_file"],
)
async def test_the_page_gives_no_line_of_a_text_that_another_file_types(manifests, druks_db, giver):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "say-hello-once.yaml").write_text(giver)
    (manifests / "sweep.yaml").write_text(SWEEP + "outputs: [{name: greeting}]\n")
    loader.load_installed_apps()
    await install_manifests(manifests)
    await seed_run(
        druks_db,
        kind="nightly-sweep-repos",
        account_id=admin.id,
        state="finished",
        result={"greeting": "Hello there"},
    )

    async with read_page_as(admin) as client:
        page = (await client.get("/api/workflows/nightly-sweep-repos")).json()

    # A run has a line only for a text that its own file types.
    assert page["manifest"]["outputs"] == [{"name": "greeting"}]
    assert page["results"] == {}


async def seed_steps(session, run_id, steps):
    """The checkpoints of a run, as DBOS and Druks record them: the name of each step and what
    it returned."""
    for number, (name, result) in enumerate(steps, start=1):
        await session.execute(
            operation_outputs.insert().values(
                workflow_uuid=run_id,
                function_id=number,
                function_name=name,
                started_at_epoch_ms=0,
            )
        )
        await StepResult.record(session, run_id=run_id, function_id=number, result=result)


async def read_texts(session, name, run) -> dict[str, str]:
    """The text answers of ``run``, a run of the Workflow file ``name``."""
    workflow = (await Catalog.current(session)).workflows[name]
    return (await RunSteps.read(session, workflow, run)).list_texts()


async def test_a_run_gives_the_text_answers_of_its_steps(manifests, druks_db):
    (manifests / "osv-scan-deps.yaml").write_text(
        SCAN.replace(
            'run: "true"}',
            'run: "true", outputs: [{name: summary, type: text}, {name: report, type: markdown}]}',
        )
    )
    loader.load_installed_apps()
    answer = {"summary": "Two old packages", "report": "# Two old packages"}
    run = await seed_run(druks_db, kind="osv-scan-deps")
    await seed_steps(
        druks_db,
        run.id,
        [
            ("osv-scan-deps.step.scan.read", {"record": None}),
            ("osv-scan-deps.step.scan.write", {"answer": answer}),
        ],
    )

    assert await read_texts(druks_db, "osv-scan-deps", run) == answer


async def test_a_run_gives_the_text_answer_of_a_step_file(manifests, druks_db):
    (manifests / "say-hello-once.yaml").write_text(
        HELLO + "outputs:\n  - {name: greeting, type: text}\n"
    )
    (manifests / "sweep.yaml").write_text(SWEEP)
    loader.load_installed_apps()
    run = await seed_run(druks_db, kind="nightly-sweep-repos")
    await seed_steps(
        druks_db,
        run.id,
        [("nightly-sweep-repos.step.hello.write", {"answer": {"greeting": "hello"}})],
    )

    assert await read_texts(druks_db, "nightly-sweep-repos", run) == {"greeting": "hello"}


async def test_a_run_gives_the_markdown_answer_of_an_agent_as_its_document_only(
    manifests, druks_db
):
    (manifests / "say-hello-once.yaml").write_text(
        HELLO.replace("run: echo hello", "prompt: Say hello.")
        + "outputs:\n  - {name: greeting, type: text}\n  - {name: letter, type: markdown}\n"
    )
    (manifests / "sweep.yaml").write_text(SWEEP)
    loader.load_installed_apps()
    answer = {"greeting": "hello", "letter": "# Hello"}
    run = await seed_run(druks_db, kind="nightly-sweep-repos")
    await seed_steps(
        druks_db, run.id, [("nightly-sweep-repos.step.hello.write", {"answer": answer})]
    )

    assert await read_texts(druks_db, "nightly-sweep-repos", run) == {"greeting": "hello"}


async def test_a_run_gives_the_text_answer_of_a_step_named_write(manifests, druks_db):
    (manifests / "sweep.yaml").write_text(
        SWEEP.replace(
            "{name: hello, uses: say-hello-once}",
            '{name: write, run: "true", outputs: [{name: greeting, type: text}]}',
        )
    )
    loader.load_installed_apps()
    run = await seed_run(druks_db, kind="nightly-sweep-repos")
    await seed_steps(
        druks_db,
        run.id,
        [
            (
                "nightly-sweep-repos.step.write",
                {"record": None, "answers": [{"greeting": "hello"}]},
            ),
            ("nightly-sweep-repos.step.write.write", {"answer": {"greeting": "hello"}}),
        ],
    )

    assert await read_texts(druks_db, "nightly-sweep-repos", run) == {"greeting": "hello"}


async def test_the_page_says_at_which_step_a_run_is(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "say-hello-once.yaml").write_text(HELLO)
    (manifests / "sweep.yaml").write_text(
        SWEEP.replace(
            "steps:",
            "inputs:\n  - {name: topic, type: text, optional: true}\n"
            "steps:\n  - {name: first, uses: say-hello-once}",
        )
        + "  - {name: approve, ask: [topic], requestChanges: first}\n"
    )
    loader.load_installed_apps()
    at_hello = await seed_run(druks_db, kind="nightly-sweep-repos", account_id=admin.id)
    at_first_again = await seed_run(druks_db, kind="nightly-sweep-repos", account_id=admin.id)
    at_approve = await seed_run(druks_db, kind="nightly-sweep-repos", account_id=admin.id)
    step = "nightly-sweep-repos.step."
    first = [(f"{step}first", {}), (f"{step}first.write", {"answer": {}})]
    hello = [(f"{step}hello", {}), (f"{step}hello.write", {"answer": {}})]
    done = {
        # A step that runs a script has no checkpoint before the script ends.
        at_hello.id: first,
        # After a request for changes, the run does the steps from the named step again.
        at_first_again.id: [
            *first,
            *hello,
            (f"{step}approve.read", {"workflow": {}}),
            ("run.running", None),
            ("changes.requested", None),
        ],
        # The file got the step ``first`` after the run went past its place.
        at_approve.id: [*hello, (f"{step}approve.read", {"workflow": {}})],
    }
    for run_id, steps in done.items():
        await seed_steps(druks_db, run_id, steps)
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        page = (await client.get("/api/workflows/nightly-sweep-repos")).json()

    assert page["currentSteps"] == {
        at_hello.id: "hello",
        at_first_again.id: "first",
        at_approve.id: "approve",
    }


async def test_a_run_is_at_the_step_of_its_agent_until_the_step_writes_the_answer(
    manifests, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "say-hello-once.yaml").write_text(
        HELLO.replace("run: echo hello", "prompt: Say hello.")
    )
    (manifests / "sweep.yaml").write_text(SWEEP + "  - {name: last, uses: say-hello-once}\n")
    loader.load_installed_apps()
    step = "nightly-sweep-repos.step."
    answered = await seed_run(druks_db, kind="nightly-sweep-repos", account_id=admin.id)
    await seed_steps(druks_db, answered.id, [(f"{step}hello.read", {"record": None})])
    # DBOS keeps the checkpoint of the agent call, and Druks keeps no result of it.
    await druks_db.execute(
        operation_outputs.insert().values(
            workflow_uuid=answered.id,
            function_id=2,
            function_name=f"{step}hello",
            started_at_epoch_ms=0,
        )
    )
    skipped = await seed_run(druks_db, kind="nightly-sweep-repos", account_id=admin.id)
    await seed_steps(druks_db, skipped.id, [(f"{step}hello.read", None)])
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        page = (await client.get("/api/workflows/nightly-sweep-repos")).json()

    assert page["currentSteps"] == {answered.id: "hello", skipped.id: "last"}


def test_the_first_message_of_a_chat_shows_the_inputs_that_fit_on_one_line_word_for_word():
    types = {"title": "text", "number": "number", "body": "markdown", "scan": "file"}
    types |= {"url": "text", "draft": "boolean"}
    inputs = [spec.Field(name=name, type=type_) for name, type_ in types.items()]
    values = {"title": "Fix [it](http://x)", "number": 7, "body": "One\nTwo", "scan": "file-1"}
    values |= {"url": "https://github.com/acme/my_repo/pull/7", "draft": False}

    run = SimpleNamespace(manifest=SimpleNamespace(inputs=inputs))
    assert ManifestWorkflow.get_input_lines(run, values) == {
        "Title": r"Fix \[it\](http://x)",
        "Number": "7",
        # An escape in a bare web address is a part of the address to Markdown.
        "Url": r"[https://github.com/acme/my\_repo/pull/7](https://github.com/acme/my_repo/pull/7)",
        "Draft": "No",
    }


async def test_the_page_and_the_check_name_the_step_files_of_a_workflow(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "say-hello-once.yaml").write_text(HELLO)
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)
    text = SWEEP + "  - {name: scan, uses: osv-scan-deps}\n"
    (manifests / "sweep.yaml").write_text(text)
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        page = (await client.get("/api/workflows/nightly-sweep-repos")).json()
        check = (
            await client.post(
                "/api/workflows/files/check", json={"text": text, "file": "sweep.yaml"}
            )
        ).json()

    assert page["stepFiles"] == check["stepFiles"] == ["say-hello-once"]


async def test_the_check_refuses_a_file_that_is_not_in_the_folder(manifests, druks_db, tmp_path):
    await Account.get_or_create(druks_db, "admin@example.com")
    outside = tmp_path / "outside.yaml"

    async with asgi_client(header_app(tmp_path)) as client:
        answer = await client.post(
            "/api/workflows/files/check", json={"text": SCAN, "file": str(outside)}, headers=ADMIN
        )

    assert (answer.status_code, outside.exists()) == (404, False)


async def test_the_check_marks_no_line_of_the_text_for_a_problem_of_another_file(
    manifests, druks_db
):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "sweep.yaml").write_text(SWEEP)
    (manifests / "say-hello-once.yaml").write_text(HELLO)
    # This one is wrong whatever the text says, so the check leaves it out.
    (manifests / "scan-old-repos.yaml").write_text("steps: [\n")
    await install_manifests(manifests)
    needs_input = HELLO + "inputs:\n  - {name: who, type: text}\n"

    async with read_page_as(admin) as client:
        checked = (
            await client.post(
                "/api/workflows/files/check",
                json={"text": needs_input, "file": "say-hello-once.yaml"},
            )
        ).json()

    [problem] = checked["problems"]
    assert problem["line"] is None
    assert problem["message"].startswith("sweep.yaml: ") and "'who'" in problem["message"]


async def test_the_first_workflow_of_an_installation_passes_the_check(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")

    async with read_page_as(admin) as client:
        checked = (await client.post("/api/workflows/files/check", json={"text": SCAN})).json()

    assert checked["problems"] == []
    assert checked["manifest"]["name"] == "osv-scan-deps"


async def test_the_check_gives_each_problem_at_its_line_or_the_workflow(manifests, druks_db):
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "say-hello-once.yaml").write_text(HELLO)
    await install_manifests(manifests)

    async with read_page_as(admin) as client:
        valid = (await client.post("/api/workflows/files/check", json={"text": SCAN})).json()
        refused = (
            await client.post(
                "/api/workflows/files/check", json={"text": SCAN.replace("steps:", "stops:")}
            )
        ).json()
        broken = (
            await client.post("/api/workflows/files/check", json={"text": "steps: [\n"})
        ).json()

    assert (valid["problems"], valid["manifest"]["name"]) == ([], "osv-scan-deps")
    # A schedule of the file runs in the installation timezone.
    assert valid["timezone"] == get_settings().timezone
    assert not refused["manifest"]
    assert not refused["timezone"]
    assert [problem["line"] for problem in refused["problems"]] == [None, 7]
    [problem] = broken["problems"]
    assert problem["line"] == 2
    assert problem["path"] is None
    assert [problem["path"] for problem in refused["problems"]] == ["steps", "stops"]


async def test_an_admin_reads_a_workflow_and_edits_a_step_under_its_name(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)
    (manifests / "say-hello-once.yaml").write_text(HELLO)
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        workflow = await client.get("/api/workflows/files/osv-scan-deps.yaml", headers=ADMIN)
        step = await client.get("/api/workflows/files/say-hello-once.yaml", headers=ADMIN)

        refused = await save_file(
            client, "say-hello-once.yaml", HELLO.replace("say-hello-once", "say-hello-twice")
        )
        edited = HELLO.replace("echo hello", "echo bye")
        saved = await save_file(client, "say-hello-once.yaml", edited)

    assert workflow.json()["text"] == SCAN
    assert (step.json()["text"], step.json()["kind"]) == (HELLO, "Step")
    assert refused.status_code == 422
    assert saved.status_code == 200
    assert (await read_installed())["say-hello-once.yaml"] == edited


async def test_a_save_of_a_new_workflow_makes_the_file_of_its_name(manifests, druks_db, tmp_path):
    await Account.get_or_create(druks_db, "admin@example.com")

    async with asgi_client(header_app(tmp_path)) as client:
        checked = await client.post(
            "/api/workflows/files/check", json={"text": SCAN}, headers=ADMIN
        )
        created = await client.post("/api/workflows/files", json={"text": SCAN}, headers=ADMIN)

    assert checked.json()["problems"] == []
    assert (created.status_code, created.json()) == (
        201,
        {"file": "osv-scan-deps.yaml", "earlierRuns": 0},
    )
    assert await read_installed() == {"osv-scan-deps.yaml": SCAN}
    # Druks writes no file.
    assert not list(manifests.iterdir())


async def test_a_duplicate_differs_from_its_file_only_in_the_name(manifests, druks_db, tmp_path):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "scan.yaml").write_text(SCAN)
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        copy = await client.get(
            "/api/workflows/files/scan.yaml", params={"duplicate": True}, headers=ADMIN
        )

    assert copy.json()["text"] == SCAN.replace("name: osv-scan-deps", "name: osv-scan-deps-copy")


async def test_a_save_does_not_replace_a_change_that_its_reader_did_not_see(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "scan.yaml").write_text(SCAN)
    address = "/api/workflows/files/scan.yaml"
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        opened = (await client.get(address, headers=ADMIN)).json()
        theirs = SCAN + "# Theirs\n"
        (await save_file(client, "scan.yaml", theirs)).raise_for_status()
        refused = await client.put(
            address,
            json={"text": SCAN + "# Mine\n", "changedAt": opened["changedAt"]},
            headers=ADMIN,
        )

    assert refused.status_code == 422
    assert refused.json()["detail"].startswith("The file changed after you opened it.")
    assert await read_installed() == {"scan.yaml": theirs}


async def test_a_save_that_the_check_refuses_gives_each_refusal_and_leaves_the_folder(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "scan.yaml").write_text(SCAN)
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        refused = await client.post("/api/workflows/files", json={"text": SCAN}, headers=ADMIN)

    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "name: The name 'osv-scan-deps' is taken by scan.yaml. An installation has one part "
        "of each name. Give this one another name."
    )
    assert await read_installed() == {"scan.yaml": SCAN}


async def test_a_save_refuses_a_file_of_another_kind(manifests, druks_db, tmp_path):
    await Account.get_or_create(druks_db, "admin@example.com")

    async with asgi_client(header_app(tmp_path)) as client:
        for text in [MAILGUN, BOUNCES, "apiVersion: druks/v1\nkind: App\nname: intake\n"]:
            file = manifests / "read-only.yaml"
            file.write_text(text)
            await install_manifests(manifests)
            address = "/api/workflows/files/read-only.yaml"
            opened = await client.get(address, headers=ADMIN)
            refused = await save_file(client, "read-only.yaml", f"{text}# An edit\n")
            kept = await client.delete(address, headers=ADMIN)
            assert opened.json()["text"] == text
            assert (refused.status_code, refused.json()["detail"]) == (
                422,
                f"kind: Druks cannot edit a {opened.json()['kind']} file here. Install the "
                "changed file with `druks apps install`.",
            )
            assert kept.status_code == 422
            assert await read_installed() == {"read-only.yaml": text}
            file.unlink()
        await install_manifests(manifests)
        refused = await client.post("/api/workflows/files", json={"text": MAILGUN}, headers=ADMIN)
        assert refused.status_code == 422
        assert await read_installed() == {}


async def test_a_save_of_a_new_workflow_replaces_no_file_of_the_folder(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    copied = SCAN.replace("osv-scan-deps", "weekly-count-repos")
    (manifests / "osv-scan-deps.yaml").write_text(copied)
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        refused = await client.post("/api/workflows/files", json={"text": SCAN}, headers=ADMIN)

    assert refused.status_code == 422
    assert refused.json()["detail"].startswith("name: There is a file osv-scan-deps.yaml already")
    assert await read_installed() == {"osv-scan-deps.yaml": copied}


async def test_a_save_of_an_edit_replaces_the_file_and_keeps_its_name(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "scan.yaml").write_text(SCAN)
    edited = SCAN.replace('run: "true"', 'run: "false"')
    renamed = SCAN.replace("osv-scan-deps", "osv-scan-repos")
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        saved = await save_file(client, "scan.yaml", edited)
        refused = await save_file(client, "scan.yaml", renamed)
        missing = await save_file(client, "other.yaml", edited)

    assert (saved.status_code, saved.json()) == (200, {"file": "scan.yaml", "earlierRuns": 0})
    assert refused.status_code == 422
    assert refused.json()["detail"].startswith(
        "name: The file scan.yaml holds the workflow 'osv-scan-deps'"
    )
    assert missing.status_code == 404
    assert await read_installed() == {"scan.yaml": edited}


async def test_a_remove_takes_the_file_unless_another_file_names_it(manifests, druks_db, tmp_path):
    await Account.get_or_create(druks_db, "admin@example.com")
    (manifests / "say-hello-once.yaml").write_text(
        HELLO.replace("Step", "Workflow").replace(
            "run: echo hello", 'runs: {onDemand: true}\nsteps:\n  - {name: hello, run: "true"}'
        )
    )
    (manifests / "nightly-sweep-repos.yaml").write_text(SWEEP)
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        refused = await client.delete("/api/workflows/files/say-hello-once.yaml", headers=ADMIN)
        removed = await client.delete(
            "/api/workflows/files/nightly-sweep-repos.yaml", headers=ADMIN
        )

    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "nightly-sweep-repos.yaml names this workflow. Remove the name from that file first."
    )
    assert (removed.status_code, removed.json()["earlierRuns"]) == (200, 0)
    assert list(await read_installed()) == ["say-hello-once.yaml"]


async def test_a_member_is_refused_on_each_route_of_the_workflow_files(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    member = await Account.get_or_create(druks_db, "member@example.com")
    headers = {IDENTITY_HEADER: member.username}
    (manifests / "osv-scan-deps.yaml").write_text(SCAN)
    await install_manifests(manifests)

    async with asgi_client(header_app(tmp_path)) as client:
        answers = [
            await client.get("/api/workflows/map", headers=headers),
            await client.get("/api/workflows/events", headers=headers),
            await client.get("/api/workflows/files/osv-scan-deps.yaml", headers=headers),
            await client.post("/api/workflows/files", json={"text": SWEEP}, headers=headers),
            await client.put(
                "/api/workflows/files/osv-scan-deps.yaml", json={"text": SCAN}, headers=headers
            ),
            await client.delete("/api/workflows/files/osv-scan-deps.yaml", headers=headers),
            await client.post("/api/workflows/files/check", json={"text": SCAN}, headers=headers),
            await client.get("/api/workflows/watchers/gmail-new-emails", headers=headers),
        ]

    assert [answer.status_code for answer in answers] == [403] * 8
    assert await read_installed() == {"osv-scan-deps.yaml": SCAN}


async def test_an_edit_of_an_invalid_file_keeps_the_name_of_the_workflow_that_druks_runs(
    manifests, druks_db, tmp_path
):
    await Account.get_or_create(druks_db, "admin@example.com")
    api = header_app(tmp_path)
    (manifests / "scan.yaml").write_text(SCAN)
    loader.load_installed_apps()
    (manifests / "scan.yaml").write_text(SCAN.replace("steps:", "stops:"))
    renamed = SCAN.replace("osv-scan-deps", "osv-scan-repos")
    await install_manifests(manifests)

    async with asgi_client(api) as client:
        refused = await save_file(client, "scan.yaml", renamed)
        saved = await save_file(client, "scan.yaml", SCAN)

    assert refused.status_code == 422
    assert refused.json()["detail"].startswith(
        "name: The file scan.yaml holds the workflow 'osv-scan-deps'"
    )
    assert saved.status_code == 200
    assert await read_installed() == {"scan.yaml": SCAN}
