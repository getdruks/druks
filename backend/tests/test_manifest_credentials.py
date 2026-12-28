import pytest
from conftest import bind_ambient_session
from druks.accounts.models import Account
from druks.apps.loader import load_installed_apps
from druks.durable import FatalError
from druks.manifests.actions import check_sign_ins
from druks.manifests.check import check_manifests
from druks.manifests.exceptions import ManifestError
from druks.manifests.steps import take_event
from druks.manifests.tables import change_file_tables
from druks.registry import get_workflow
from druks.secrets.datastructures import Audience
from druks.secrets.models import VaultSecret
from druks.services import Service, auth
from druks.services.exceptions import NoApiKeyError, NoSignInError
from druks.testing import seed_run
from druks.workflows import _bind_instance
from sqlalchemy import select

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
                raise NoApiKeyError(cls)
            return LedgerClient(key)

    (manifests / "watcher.yaml").write_text(WATCHER)
    return Ledger


@pytest.fixture
def entries(manifests, ledger):
    (manifests / "shared.yaml").write_text(SHARED)
    (manifests / "personal.yaml").write_text(PERSONAL)
    load_installed_apps()
    return ledger


@pytest.fixture
async def sign_in(ledger, druks_db):
    bind_ambient_session(druks_db)
    await ledger.connect({"client_id": "id", "client_secret": "secret"})
    owner = await Account.get_or_create(druks_db, "ana@example.com")
    row = await VaultSecret.connect(
        druks_db,
        Audience.service(ledger.slug),
        account_id=owner.id,
        refresh_token="token",
        scopes=[],
    )
    row.apps = ["personal-entries", "bookkeeping"]
    await druks_db.flush()
    await druks_db.refresh(row, ["account"])
    return row


async def require_connection(cls, connection) -> "LedgerClient":
    return LedgerClient(connection.id)


def test_the_client_must_also_take_no_sign_in(manifests, ledger, monkeypatch):
    monkeypatch.setattr(ledger, "get_client", classmethod(require_connection))

    with pytest.raises(ManifestError) as refused:
        check_manifests([], installation=manifests)

    assert "get_client(connection=None)" in str(refused.value)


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
    [start] = await take_event(druks_db, "ledger.entry_added", {"entry_id": "one"})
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
    [start] = await take_event(druks_db, "ledger.entry_added", {"entry_id": "one"})

    assert start["workflow"] == "bookkeeping.review"
    assert start["key"] == "one"


async def test_a_card_call_cannot_use_the_callers_sign_in(entries, sign_in, druks_db):
    workflow = get_workflow("shared-entries")()
    workflow.account = await druks_db.get(Account, sign_in.account_id)
    workflow.account_id = sign_in.account_id

    with pytest.raises(FatalError) as stopped:
        await workflow.try_step("read", {})

    assert str(stopped.value).endswith(str(NoApiKeyError(entries)))


async def test_a_personal_event_skips_the_shared_workflow(entries, sign_in, druks_db, caplog):
    bind_ambient_session(druks_db)
    event = {"entry_id": "one", "sign_in": sign_in.id}
    [start] = await take_event(druks_db, "ledger.entry_added", event)

    assert "ledger.entry_added" in caplog.text and "shared-entries" in caplog.text
    assert start["workflow"] == "personal-entries"
    assert start["account"] == sign_in.account_id
    assert start["row"] == f"{sign_in.id}/one"
    assert start["inputs"] == {"account": sign_in.id}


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

    assert str(stopped.value).endswith(str(NoSignInError(entries)))


async def test_a_typed_login_needs_a_client_on_the_card(entries, druks_db):
    await entries.connect({"api_key": "team"})
    [account] = get_workflow("personal-entries").manifest.inputs

    with pytest.raises(NoSignInError):
        await check_sign_ins(druks_db, {"account": "ana"}, {"account": account})


@pytest.fixture
async def saved_entry(manifests, sign_in, druks_db, direct_steps):
    bind_ambient_session(druks_db)
    (manifests / "app.yaml").write_text(APP)
    load_installed_apps()
    await (await druks_db.connection()).run_sync(change_file_tables)
    event = {"entry_id": "one", "sign_in": sign_in.id}
    [start] = await take_event(druks_db, "ledger.entry_added", event)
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

    assert str(stopped.value).endswith(str(NoSignInError(ledger)))


async def test_a_save_with_two_user_fields_leaves_both_empty(manifests, sign_in, druks_db):
    bind_ambient_session(druks_db)
    (manifests / "app.yaml").write_text(
        APP.replace("    saves:", "      - {name: editor, type: user}\n    saves:")
    )
    load_installed_apps()
    await (await druks_db.connection()).run_sync(change_file_tables)
    event = {"entry_id": "one", "sign_in": sign_in.id}
    [start] = await take_event(druks_db, "ledger.entry_added", event)
    table = get_workflow(start["workflow"]).subject.__table__

    assert (await druks_db.execute(select(table.c.owner, table.c.editor))).one() == (None, None)


class LedgerClient:
    calls = ("read", "list_entries")

    def __init__(self, reader: str):
        self.reader = reader

    async def read(self) -> dict:
        return {"reader": self.reader}

    async def list_entries(self, position):
        return position, []
