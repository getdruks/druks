from unittest.mock import call, patch

import pytest
from conftest import bind_ambient_session
from druks import signals
from druks.accounts.models import Account
from druks.apps.loader import load_installed_apps
from druks.durable import FatalError, Run
from druks.manifests.actions import StartRoute
from druks.manifests.check import check_manifests
from druks.manifests.datastructures import WatchedCard
from druks.manifests.exceptions import ManifestError, WatcherNotConnectedError
from druks.manifests.models import WatcherPosition
from druks.manifests.starts import EventDelivery
from druks.manifests.tables import change_file_tables
from druks.registry import get_workflow
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Service, auth
from druks.services.base import ScopedService
from druks.services.exceptions import ServiceNotConnectedError
from druks.testing import seed_run
from druks.workflows import _bind_instance
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

NO_KEY = "The ledger holds no API key."
NO_SIGN_IN = "Its connection holds no sign-in client. An admin adds one in Settings → Connections."
WATCHER = """
apiVersion: druks/v1
kind: Watcher
name: new-entries
watches: ledger
runs: {onSchedule: "0 * * * *"}
emits: {name: ledger.entry_added, fields: [entry_id]}
call: ledger.list_entries
"""

SHARED = """
apiVersion: druks/v1
kind: Workflow
name: shared-entries
runs: {onEvent: {ledger.entry_added: {}}}
steps:
  - name: read
    call: ledger.read
    outputs: [{name: reader, type: text}]
"""

PERSONAL = """
apiVersion: druks/v1
kind: Workflow
name: personal-entries
runs: {onEvent: {ledger.entry_added: {subject: "{{ event.entry_id }}"}}}
inputs: [{name: account, type: ledger}]
steps:
  - name: read
    call: ledger.read
    access: [ledger]
    outputs: [{name: reader, type: text}]
"""

APP = """
apiVersion: druks/v1
kind: App
name: bookkeeping
records:
  - name: LedgerEntry
    fields:
      - {name: entry_id, type: text, key: true}
      - {name: owner, type: user}
    saves: {onEvent: {ledger.entry_added: {}}}
workflows:
  - name: review
    record: LedgerEntry
    runs: {onEvent: {ledger.entry_added: {}}}
    steps: [{name: read, call: ledger.read}]
  - name: process
    record: LedgerEntry
    runs: {onRecordAdd: true}
    steps:
      - name: read
        call: ledger.read
        actor: owner
        access: [ledger]
        outputs: [{name: reader, type: text}]
    outputs: [{name: reader}]
"""


@pytest.fixture
def ledger(declared_services, manifests):
    class Ledger(Service):
        host = "api.ledger.test"

        class Authentication(auth.Authentication):
            api_key = auth.ApiKey()
            sign_in = auth.SignIn(
                authorization_endpoint="https://ledger.test/authorize",
                token_endpoint="https://ledger.test/token",
                identity_endpoint="https://ledger.test/me",
                identity_key="sub",
            )

        @classmethod
        async def get_client(cls, connection=None) -> LedgerClient:
            if connection:
                return LedgerClient(connection.id)
            key = (await cls.get()).secrets.get("api_key")

            if not key:
                raise ServiceNotConnectedError(cls.slug, NO_KEY)
            return LedgerClient(key)

    (manifests / "watcher.yaml").write_text(WATCHER)
    return Ledger


@pytest.fixture
def entries(manifests, ledger):
    (manifests / "shared.yaml").write_text(SHARED)
    (manifests / "personal.yaml").write_text(PERSONAL)
    load_installed_apps()
    return ledger


async def add_sign_in(
    session: AsyncSession, username: str, apps: list[str], service: str = "ledger"
) -> VaultSecret:
    owner = await Account.get_or_create(session, username)
    row = await VaultSecret.connect(
        session,
        Audience.service(service),
        account_id=owner.id,
        refresh_token="token",
        scopes=[],
    )
    row.apps = apps
    await session.flush()
    await session.refresh(row, ["account"])
    return row


@pytest.fixture
async def sign_in(ledger, druks_db):
    bind_ambient_session(druks_db)
    await ledger.connect({"client_id": "id", "client_secret": "secret"})
    return await add_sign_in(druks_db, "ana@example.com", ["personal-entries", "bookkeeping"])


async def tick(session: AsyncSession) -> list[Run]:
    watcher = get_workflow("new-entries")
    polls = select(Run).where(Run.kind == watcher.kind).order_by(Run.id)
    previous = set(await session.scalars(polls))
    await watcher.dispatch()
    return [run for run in await session.scalars(polls) if run not in previous]


async def poll(run: Run):
    instance, _ = _bind_instance(
        get_workflow(run.kind), await run.get_subject(), {}, account=run.account
    )
    instance._workflow_id = run.id
    with patch.object(signals, "publish") as publish:
        await instance.run_multistep()

    [event] = publish.await_args_list
    # The first argument is the session.
    return call(*event.args[1:], **event.kwargs)


async def require_connection(cls, connection) -> "LedgerClient":
    return LedgerClient(connection.id)


def test_the_client_must_also_take_no_sign_in(manifests, ledger, monkeypatch):
    monkeypatch.setattr(ledger, "get_client", classmethod(require_connection))

    with pytest.raises(ManifestError) as refused:
        check_manifests([], installation=manifests)

    assert "get_client(connection=None)" in str(refused.value)


async def test_the_next_tick_polls_the_card_in_place_of_each_allowed_sign_in(
    entries, sign_in, druks_db, direct_steps
):
    bind_ambient_session(druks_db)
    second = await add_sign_in(druks_db, "bo@example.com", ["personal-entries"])
    await add_sign_in(druks_db, "dee@example.com", [])

    first_run, second_run = await tick(druks_db)
    for run, row in ((first_run, sign_in), (second_run, second)):
        assert run.account_id == row.account_id
        assert await poll(run) == call("ledger.entry_added", entry_id=row.id, sign_in=row.id)

    card = await entries.connect({"api_key": "team"})
    [shared] = await tick(druks_db)
    assert shared.account_id == (await Account.get_default(druks_db)).id
    assert await shared.get_subject() == WatchedCard(id=entries.slug).identity
    assert await poll(shared) == call("ledger.entry_added", entry_id="team")
    positions = await druks_db.scalars(select(WatcherPosition.secret_id))
    assert set(positions) == {sign_in.id, second.id, card.id}


async def test_only_the_owner_can_list_or_open_a_sign_in_poll_after_a_switch_to_the_key(
    entries, sign_in, druks_db, direct_steps, druks_client
):
    bind_ambient_session(druks_db)
    [personal] = await tick(druks_db)
    await entries.connect({"api_key": "team"})
    [shared] = await tick(druks_db)
    other = await Account.get_or_create(druks_db, "op@example.com")
    plain = await seed_run(druks_db, kind="shared-entries", account_id=sign_in.account_id)
    kinds = [personal.kind, plain.kind]

    owned = await Run.list_latest_for_workflows(druks_db, kinds, sign_in.account, limit=2)
    visible = await Run.list_latest_for_workflows(druks_db, kinds, other, limit=2)
    assert owned[personal.kind] == [shared, personal]
    assert visible == {shared.kind: [shared], plain.kind: [plain]}
    assert (await druks_client.get(f"/api/runs/{personal.id}")).status_code == 404
    assert (await druks_client.get(f"/api/runs/{shared.id}")).status_code == 200


async def test_a_pending_sign_in_poll_stops_when_the_key_replaces_the_client(
    entries, sign_in, druks_db, direct_steps
):
    bind_ambient_session(druks_db)
    [run] = await tick(druks_db)
    await entries.connect({"api_key": "team"})

    with pytest.raises(WatcherNotConnectedError) as stopped:
        await poll(run)

    assert str(stopped.value).endswith(NO_SIGN_IN)


@pytest.mark.parametrize(
    ("first_card", "second_card"),
    [({"api_key": "team"}, {"client_id": "id", "client_secret": "secret"}), (None, None)],
    ids=["the client replaces the key", "no card"],
)
async def test_a_card_poll_stops_when_the_card_holds_no_key(
    entries, druks_db, direct_steps, first_card, second_card
):
    bind_ambient_session(druks_db)
    await Account.get_or_create(druks_db, "ana@example.com")
    if first_card:
        await entries.connect(first_card)
    [run] = await tick(druks_db)
    if second_card:
        await entries.connect(second_card)

    with pytest.raises(WatcherNotConnectedError) as stopped:
        await poll(run)

    assert type(stopped.value.__cause__) is ServiceNotConnectedError


@pytest.mark.parametrize(
    ("file", "reason"),
    [
        (
            SHARED.replace("call: ledger.read", "call: ledger.read\n    access: [ledger]"),
            "nothing gives the step a sign-in",
        ),
        (PERSONAL.replace("    access: [ledger]", ""), "the step has no 'access'"),
    ],
)
def test_only_a_call_with_a_sign_in_needs_access(manifests, ledger, file, reason):
    (manifests / "bookkeeping.yaml").write_text(APP)
    (manifests / "workflow.yaml").write_text(file)

    with pytest.raises(ManifestError) as refused:
        check_manifests([], installation=manifests)

    [message] = str(refused.value).splitlines()
    assert reason in message


def test_a_record_key_requires_access_only_for_its_service(manifests, ledger):
    (manifests / "accounts.yaml").write_text("""
apiVersion: druks/v1
kind: App
name: accounts_book
records:
  - name: LedgerAccount
    fields: [{name: account, type: ledger, key: true}]
workflows:
  - name: check_account
    record: LedgerAccount
    runs: {onDemand: true}
    steps: [{name: read, call: ledger.read}]
  - name: check_card
    runs: {onDemand: true}
    steps: [{name: read, call: ledger.read}]
""")
    with pytest.raises(ManifestError) as refused:
        check_manifests([], installation=manifests)

    [message] = str(refused.value).splitlines()
    assert "workflows.0.steps.0.access" in message and "the step has no 'access'" in message


async def test_a_card_event_starts_only_the_shared_workflow_and_uses_the_key(entries, druks_db):
    await entries.connect({"api_key": "team"})
    [start] = await EventDelivery.list_event_starts(
        druks_db, "ledger.entry_added", {"entry_id": "one"}
    )
    assert start["workflow"] == "shared-entries"
    workflow = get_workflow(start["workflow"])()
    workflow.account = await Account.get_or_create(druks_db, "ana@example.com")

    assert await workflow.try_step("read", {}) == {"answer": {"reader": "team"}}


async def test_a_card_event_saves_a_row_without_a_user_field(manifests, ledger, druks_db):
    (manifests / "app.yaml").write_text("""
apiVersion: druks/v1
kind: App
name: bookkeeping
records:
  - name: LedgerEntry
    fields: [{name: entry_id, type: text, key: true}]
    saves: {onEvent: {ledger.entry_added: {}}}
workflows:
  - name: review
    record: LedgerEntry
    runs: {onEvent: {ledger.entry_added: {}}}
    steps: [{name: read, call: ledger.read}]
""")
    load_installed_apps()
    await (await druks_db.connection()).run_sync(change_file_tables)
    [start] = await EventDelivery.list_event_starts(
        druks_db, "ledger.entry_added", {"entry_id": "one"}
    )

    assert start["workflow"] == "bookkeeping.review"
    assert start["key"] == "one"


async def test_a_card_call_cannot_use_the_callers_sign_in(entries, sign_in, druks_db):
    workflow = get_workflow("shared-entries")()
    workflow.account = await druks_db.get(Account, sign_in.account_id)
    workflow.account_id = sign_in.account_id

    with pytest.raises(FatalError) as stopped:
        await workflow.try_step("read", {})

    assert str(stopped.value).endswith(NO_KEY)


async def test_a_personal_event_skips_the_shared_workflow(entries, sign_in, druks_db, caplog):
    bind_ambient_session(druks_db)
    event = {"entry_id": "one", "sign_in": sign_in.id}
    [start] = await EventDelivery.list_event_starts(druks_db, "ledger.entry_added", event)

    assert "ledger.entry_added" in caplog.text and "shared-entries" in caplog.text
    assert start["workflow"] == "personal-entries"
    assert start["account"] == sign_in.account_id
    assert start["row"] == f"{sign_in.id}/one"
    assert start["inputs"] == {"account": sign_in.id}


# ``find_agent`` is a checkpoint of the base class, ``report_steps`` is a method, and
# ``runners`` is an attribute.
@pytest.mark.parametrize("slug", ["find_agent", "report_steps", "runners"])
async def test_a_service_with_the_name_of_a_part_of_the_workflow_class_takes_no_place_there(
    manifests, ledger, druks_db, slug
):
    bind_ambient_session(druks_db)
    service = type("Renamed", (ledger,), {"slug": slug})
    (manifests / "watcher.yaml").write_text(WATCHER.replace("ledger", slug))
    (manifests / "personal.yaml").write_text(PERSONAL.replace("ledger", slug))
    load_installed_apps()
    await service.connect({"client_id": "id", "client_secret": "secret"})
    sign_in = await add_sign_in(druks_db, "ana@example.com", ["personal-entries"], slug)
    workflow = get_workflow("personal-entries")()
    workflow.account = sign_in.account
    workflow.account_id = sign_in.account_id

    sample = {"workflow": {"account": sign_in.id}}
    assert await workflow.try_step("read", sample) == {"answer": {"reader": sign_in.id}}
    assert type(getattr(workflow, slug)) is not ScopedService
    assert service.list_sign_in_apps() == ["personal-entries"]


async def test_a_step_with_a_sign_in_input_stops_after_a_switch_to_the_key(
    entries, sign_in, druks_db
):
    bind_ambient_session(druks_db)
    workflow = get_workflow("personal-entries")()
    workflow.account = await druks_db.get(Account, sign_in.account_id)
    workflow.account_id = sign_in.account_id
    sample = {"workflow": {"account": sign_in.id}}
    assert await workflow.try_step("read", sample) == {"answer": {"reader": sign_in.id}}

    await entries.connect({"api_key": "team"})
    with pytest.raises(FatalError) as stopped:
        await workflow.try_step("read", sample)

    assert str(stopped.value).endswith(NO_SIGN_IN)


async def test_a_typed_login_needs_a_client_on_the_card(entries, druks_db):
    await entries.connect({"api_key": "team"})
    body = StartRoute(get_workflow("personal-entries")).body

    with pytest.raises(ServiceNotConnectedError, match=NO_SIGN_IN):
        await body.check_given(druks_db, {"account": "ana"})


@pytest.fixture
async def saved_entry(manifests, sign_in, druks_db, direct_steps):
    bind_ambient_session(druks_db)
    (manifests / "app.yaml").write_text(APP)
    load_installed_apps()
    await (await druks_db.connection()).run_sync(change_file_tables)
    event = {"entry_id": "one", "sign_in": sign_in.id}
    [start] = await EventDelivery.list_event_starts(druks_db, "ledger.entry_added", event)
    assert start["workflow"] == "bookkeeping.process"
    caller = await Account.get_or_create(druks_db, "bo@example.com")
    workflow = get_workflow(start["workflow"])
    row = await druks_db.get(workflow.subject, start["row"])
    run = await seed_run(druks_db, kind=workflow.kind, subject=row, account_id=caller.id)
    instance, _ = _bind_instance(workflow, row.identity, start["inputs"], account=caller)
    instance._workflow_id = run.id
    return instance


async def test_a_saved_entry_starts_a_call_as_its_owner(saved_entry, sign_in):
    assert await saved_entry.run_multistep() == {"reader": sign_in.id}


async def test_an_actor_cannot_use_the_card_key(saved_entry, ledger, druks_db):
    bind_ambient_session(druks_db)
    await ledger.connect({"api_key": "team"})

    with pytest.raises(FatalError) as stopped:
        await saved_entry.run_multistep()

    assert str(stopped.value).endswith(NO_SIGN_IN)


async def test_a_save_with_two_user_fields_leaves_both_empty(manifests, sign_in, druks_db):
    bind_ambient_session(druks_db)
    (manifests / "app.yaml").write_text(
        APP.replace("    saves:", "      - {name: editor, type: user}\n    saves:")
    )
    load_installed_apps()
    await (await druks_db.connection()).run_sync(change_file_tables)
    event = {"entry_id": "one", "sign_in": sign_in.id}
    [start] = await EventDelivery.list_event_starts(druks_db, "ledger.entry_added", event)
    table = get_workflow(start["workflow"]).subject.__table__

    assert (await druks_db.execute(select(table.c.owner, table.c.editor))).one() == (None, None)


class LedgerClient:
    calls = ("read", "list_entries")

    def __init__(self, reader: str):
        self.reader = reader

    async def read(self) -> dict:
        return {"reader": self.reader}

    async def list_entries(self, position):
        return position, [{"entry_id": self.reader}]
