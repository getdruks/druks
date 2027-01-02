import contextlib
import os
import shutil
import sys
import textwrap
import traceback
from datetime import UTC, datetime, timedelta
from importlib import import_module
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from conftest import connect_service, install_service, snapshot_webhooks
from druks import cli, ui
from druks.accounts.context import current_account_id
from druks.accounts.dependencies import current_account, current_session_account
from druks.accounts.enums import AccountKind, Role
from druks.accounts.models import Account
from druks.agents.models import Agent
from druks.agents.routes import router as agents_router
from druks.api import artifacts, runs, subjects
from druks.api.exceptions import WorkflowBusy
from druks.api.server import _row_refused_handler
from druks.apps import loader
from druks.apps.exceptions import AppSubjectContractError
from druks.browser import BrowserClient
from druks.catalog import Catalog
from druks.chat.channels.whatsapp.constants import WAHA_AUDIENCE
from druks.chat.constants import CONVERSATION_HEADER
from druks.chat.enums import ConversationSource
from druks.chat.models import Conversation
from druks.chat.workflows import RunTask
from druks.durable.dbos_state import workflow_status
from druks.durable.exceptions import FatalError, RunOverlapError
from druks.durable.models import Artifact, Run
from druks.events.models import Event
from druks.exceptions import ObjectNotFound, PermissionDenied, ValidationError
from druks.files import File
from druks.files.models import FileRecord
from druks.files.routes import router as files_router
from druks.inbox.routes import router as inbox_router
from druks.manifests import actions, spec
from druks.manifests.check import check_manifests
from druks.manifests.constants import TIMER_WORKFLOW
from druks.manifests.datastructures import Changes
from druks.manifests.exceptions import (
    ManifestError,
    RowNotFoundError,
    RowRefusedError,
    ServiceFileError,
    TableChangeError,
    TableMismatchError,
)
from druks.manifests.models import RecordRow
from druks.manifests.routes import router as workflows_router
from druks.manifests.starts import EventDelivery
from druks.manifests.steps import get_asked, get_box_secrets
from druks.manifests.tables import change_file_tables, check_file_tables, list_table_changes
from druks.mcp.gateway import routes as gateway
from druks.models import Base
from druks.notifications import routes as notification_routes
from druks.notifications.exceptions import AnswerNotAllowedError
from druks.notifications.models import Notification
from druks.notifications.services import get_run_card, validate_in_app_answer
from druks.prompts.resolver import get_template_from_text
from druks.registry import (
    app_registry,
    get_app,
    get_instruction,
    get_workflow,
    iter_instructions,
    iter_workflows,
    service_registry,
)
from druks.sandbox.datastructures import SandboxSecret
from druks.secrets.datastructures import Audience
from druks.secrets.enums import SecretKind
from druks.secrets.models import VaultSecret
from druks.services import Connection, Service, auth
from druks.services.exceptions import ServiceNotConnectedError
from druks.services.github import Github
from druks.services.github.exceptions import GitHubAppNotInstalledError
from druks.settings import Settings, configure_settings
from druks.teams.models import Team
from druks.testing import asgi_client, configure_app_for_test, make_settings, seed_call, seed_run
from druks_field_notes.models import Note
from fastapi import FastAPI
from fastapi.testclient import TestClient
from githubkit.exception import RequestFailed
from githubkit.response import Response
from psycopg.errors import ForeignKeyViolation
from pydantic import BaseModel
from sqlalchemy import insert, inspect, select, text, update
from sqlalchemy.exc import IntegrityError


def declare_gmail():
    """Declare the service Gmail, which people sign in to, so a field can be typed with it."""

    class Gmail(Service):
        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://accounts.google.com/o/oauth2/v2/auth",
                token_endpoint="https://oauth2.googleapis.com/token",
                identity_endpoint="https://openidconnect.googleapis.com/v1/userinfo",
                identity_key="sub",
            )


APP_FILE = """
apiVersion: druks/v1
kind: App
name: peer_tracker
icon: binoculars
description: Follows what each peer ships.
"""


def test_an_app_file_in_the_manifests_folder_is_an_app(manifests):
    (manifests / "peer-tracker.yaml").write_text(APP_FILE)

    loader.load_installed_apps()

    app = get_app("peer_tracker")
    assert (app.icon, app.description) == ("binoculars", "Follows what each peer ships.")
    assert app.package == "druks_manifest_peer_tracker"
    assert not app.discover()
    assert not app.package_dir()


def test_a_wrong_file_stops_the_load_and_the_error_names_the_file(manifests):
    path = manifests / "peer-tracker.yaml"
    path.write_text(APP_FILE + "colour: blue\n")

    with pytest.raises(ManifestError) as refused:
        loader.load_installed_apps()

    assert str(refused.value).startswith(f"{path.name}: colour: ")


def test_the_check_command_refuses_the_name_of_an_installed_python_app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "notes.yaml"
    path.write_text(APP_FILE.replace("peer_tracker", "field_notes"))
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path)])

    with pytest.raises(SystemExit) as exited:
        cli.main()

    assert str(exited.value.code) == (
        f"druks check manifest:\n{path}: name: An installed Python app has the name "
        "'field_notes'. An App file cannot take it. Give the app of the file another name."
    )


def test_an_app_file_cannot_take_the_name_workflows(manifests):
    path = manifests / "workflows.yaml"
    path.write_text(APP_FILE.replace("peer_tracker", "workflows"))

    with pytest.raises(ManifestError) as refused:
        loader.load_installed_apps()

    assert str(refused.value) == (
        f"{path.name}: name: An app cannot take the name 'workflows'. The dashboard has its own "
        "page at /workflows. Give the app another name."
    )


async def test_an_app_file_can_take_the_name_of_a_platform_path(manifests, druks_db):
    (manifests / "transcripts.yaml").write_text(APP_FILE.replace("peer_tracker", "transcripts"))
    loader.load_installed_apps()

    async with asgi_client(mount_app_files()) as client:
        home = await client.get("/api/apps/transcripts/pages")

    assert home.json()["title"] == "Transcripts"


def test_druks_toml_turns_off_an_app_file_and_the_check_still_reads_it(
    tmp_path, monkeypatch, manifests
):
    configuration = tmp_path / "druks.toml"
    configuration.write_text("[apps.peer_tracker]\nenabled = false\n")
    monkeypatch.setenv("DRUKS_CONFIG", str(configuration))
    configure_settings(Settings().model_copy(update={"data_dir": tmp_path}))
    path = manifests / "peer-tracker.yaml"
    path.write_text(APP_FILE)

    loader.load_installed_apps()

    assert "peer_tracker" not in app_registry
    path.write_text(APP_FILE + "colour: blue\n")
    with pytest.raises(ManifestError):
        loader.load_installed_apps()


@pytest.fixture
def pinger(tmp_path, monkeypatch, declared_services):
    """An installed Python app whose webhook publishes the event ``pinger.pinged``."""
    package = tmp_path / "druks_pinger"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "app.py").write_text(
        textwrap.dedent("""
            from druks.apps import App


            class Pinger(App):
                name = "pinger"
        """)
    )
    (package / "webhooks.py").write_text(
        textwrap.dedent("""
            from druks.webhooks import Webhook, WebhookEvent


            class Pinged(WebhookEvent):
                name = "pinger.pinged"
                host: str
                owner: str
                fields: list[str]


            class Pings(Webhook):
                provider = "pinger"
                category = "pings"
        """)
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    entry = EntryPoint(name="pinger", value="druks_pinger.app:Pinger", group="druks.apps")
    monkeypatch.setattr(loader, "entry_points", lambda *, group: [entry])
    restore_webhooks = snapshot_webhooks()
    yield
    restore_webhooks()
    for name in [name for name in sys.modules if name.startswith("druks_pinger")]:
        del sys.modules[name]


PINGS = """
records:
  - name: Ping
    fields:
      - name: host
        type: slug
        key: true
    saves:
      onEvent:
        pinger.pinged: {}
"""


def test_the_command_reads_the_events_of_the_apps_that_the_installation_enables(
    manifests, pinger, monkeypatch, capsys
):
    builtin = [
        entry for entry in entry_points(group="druks.apps") if entry.name in ("core", "chat")
    ]
    installed = [*builtin, *loader.entry_points(group="druks.apps")]
    monkeypatch.setattr(loader, "entry_points", lambda *, group: installed)
    path = manifests / "peer-tracker.yaml"
    path.write_text(APP_FILE + PINGS)
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", str(path)])

    cli.main()

    assert capsys.readouterr().out == f"{path}: ok\n"


RECORDS = """
records:
  - name: Peer
    fields:
      - name: repo
        type: repository
        key: true
      - name: title
        type: text
      - name: profile
        type: markdown
      - name: handle
        type: slug
      - name: stage
        type: text
        choices: [new, known]
      - name: score
        type: number
      - name: active
        type: boolean
      - name: due
        type: time
      - name: product
        type: Product
      - name: tags
        type: text
        many: true
      - name: features
        type: Feature
        many: true
  - name: Product
    fields:
      - name: name
        type: slug
        key: true
      - name: features
        type: Feature
        many: true
  - name: Feature
    fields:
      - name: title
        type: text
        key: true
  - name: Inbox
    fields:
      - name: account
        type: gmail
        key: true
workflows:
  - name: compare_peer
    record: Peer
    steps:
      - name: compare
        run: "true"
"""


async def load_records(manifests, session, name, records=RECORDS, change_tables=True):
    """Load an App file named ``name`` with ``records``, bring its tables to the file as
    ``druks init-db`` does unless ``change_tables`` is false, and give the module that
    holds its classes. A second call with other records changes the file. Each test
    takes a name of its own, because Python keeps a class after the test."""

    if "gmail" not in service_registry:
        declare_gmail()
    # Each run of druks init-db is a new process, which knows no table of the file yet.
    for table in [
        table for table in Base.metadata.tables.values() if table.name.startswith(f"{name}_")
    ]:
        Base.metadata.remove(table)
    (manifests / f"{name}.yaml").write_text(APP_FILE.replace("peer_tracker", name) + records)
    loader.load_installed_apps()
    if change_tables:
        connection = await session.connection()
        await connection.run_sync(change_file_tables)
    return sys.modules[f"druks_manifest_{name}.manifest"]


async def add_row(session, record, values):
    """Write a row by the names of the fields, through the table of the record."""
    table = record.__table__
    return await session.scalar(insert(table).values(values).returning(table.c.id))


ATTRIBUTE_NAMES = """
records:
  - name: Peer
    fields:
      - {name: repo, type: repository, key: true}
      - {name: identity, type: text}
      - {name: subject_type, type: text}
      - {name: get_summary, type: text}
      - {name: list_summaries, type: text}
      - {name: metadata, type: text}
      - {name: session, type: text}
      - {name: features, type: Feature, many: true}
  - name: Feature
    fields:
      - {name: title, type: text, key: true}
      - {name: peer_id, type: text}
workflows:
  - name: compare_peer
    record: Peer
    steps:
      - {name: compare, run: "true"}
"""


async def test_a_field_takes_the_name_of_an_attribute_of_a_record_of_druks(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "attribute_names", ATTRIBUTE_NAMES)
    values = {
        "repo": "getdruks/druks",
        "identity": "the identity",
        "subject_type": "the subject type",
        "get_summary": "the summary",
        "list_summaries": "the summaries",
        "metadata": "the metadata",
        "session": "the session",
    }
    peer_id = await add_row(druks_db, records.Peer, values)
    await add_row(
        druks_db,
        records.Feature,
        {"_peer_id": peer_id, "title": "Sandboxes", "peer_id": "the peer"},
    )

    peer = await druks_db.scalar(select(records.Peer))
    row = (await druks_db.execute(select(records.Peer.__table__))).mappings().one()
    feature = (await druks_db.execute(select(records.Feature.__table__))).mappings().one()

    assert {name: row[name] for name in values} == values
    assert feature["peer_id"] == "the peer"
    assert peer.identity == {"app": "attribute_names", "type": "peer", "id": peer_id}
    assert peer.get_summary().key == "getdruks/druks"


TRACKED = """
records:
  - name: Peer
    fields:
      - {name: repo, type: repository, key: true}
      - {name: website, type: text}
      - {name: score, type: number}
      - {name: stage, type: text}
      - {name: team, type: Team}
  - name: Team
    fields:
      - {name: name, type: slug, key: true}
  - name: Product
    fields:
      - {name: name, type: slug, key: true}
"""


def read_columns(sync, table):
    return {
        column["name"]: (str(column["type"]), column["nullable"])
        for column in inspect(sync).get_columns(table)
    }


async def test_a_record_with_the_name_of_a_model_of_druks_keeps_its_table_and_subject_type(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests,
        druks_db,
        "model_names",
        TRACKED
        + "workflows:\n  - name: welcome_team\n    record: Team\n    steps:\n"
        + '      - {name: welcome, run: "true"}\n',
    )

    assert [
        mapper.class_ for mapper in Base.registry.mappers if mapper.class_.__name__ == "Team"
    ] == [Team]
    assert records.Team.__table__.name == "model_names_team"
    assert records.Team.subject_type == "team"
    assert records.Peer.__table__.name == "model_names_peer"


async def test_a_removed_field_keeps_its_column_and_its_data_and_each_run_names_it(
    manifests, declared_services, druks_db, caplog
):
    records = await load_records(manifests, druks_db, "kept_column", TRACKED)
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "website": "druks.ai"})
    without_website = TRACKED.replace(
        "      - {name: website, type: text}\n", "      - {name: notes, type: text}\n"
    )

    caplog.set_level("INFO", logger="druks.manifests.tables")
    await load_records(manifests, druks_db, "kept_column", without_website)
    await load_records(manifests, druks_db, "kept_column", without_website)

    website = await druks_db.scalar(text("SELECT website FROM kept_column_peer"))
    assert website == "druks.ai"
    assert caplog.messages == 2 * [
        "The App file 'kept_column' gives the record 'Peer' no column 'website'. Druks "
        "keeps the column 'website' of the table 'kept_column_peer' with its data."
    ]


async def test_a_kept_table_of_an_app_belongs_to_no_app_with_a_shorter_name(
    manifests, declared_services, druks_db, caplog
):
    vendor = (
        "records:\n  - name: Vendor\n    fields:\n      - {name: name, type: slug, key: true}\n"
    )
    contract = "  - name: Contract\n    fields:\n      - {name: code, type: slug, key: true}\n"
    longer = manifests / "shared_prefix_more.yaml"
    longer.write_text(APP_FILE.replace("peer_tracker", "shared_prefix_more") + vendor + contract)
    await load_records(manifests, druks_db, "shared_prefix", TRACKED)
    longer.write_text(APP_FILE.replace("peer_tracker", "shared_prefix_more") + vendor)

    caplog.set_level("INFO", logger="druks.manifests.tables")
    await load_records(manifests, druks_db, "shared_prefix", TRACKED)

    assert caplog.messages == [
        "The App file 'shared_prefix_more' has no record for the table "
        "'shared_prefix_more_contract'. Druks keeps the table with its data."
    ]


async def test_a_removed_record_keeps_its_table_and_each_run_names_it(
    manifests, declared_services, druks_db, caplog
):
    records = await load_records(manifests, druks_db, "kept_table", TRACKED)
    await add_row(druks_db, records.Product, {"name": "druks"})
    without_product = TRACKED.split("  - name: Product")[0]

    caplog.set_level("INFO", logger="druks.manifests.tables")
    await load_records(manifests, druks_db, "kept_table", without_product)
    await load_records(manifests, druks_db, "kept_table", without_product)

    assert await druks_db.scalar(text("SELECT name FROM kept_table_product")) == "druks"
    assert caplog.messages == 2 * [
        "The App file 'kept_table' has no record for the table 'kept_table_product'. "
        "Druks keeps the table with its data."
    ]


async def test_druks_refuses_a_field_whose_type_changed_and_changes_no_table(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "changed_type", TRACKED)

    with pytest.raises(TableChangeError) as refused:
        await load_records(
            manifests,
            druks_db,
            "changed_type",
            TRACKED.replace("{name: score, type: number}", "{name: score, type: text}")
            + "      - {name: notes, type: text}\n",
        )

    assert str(refused.value) == (
        "The App file 'changed_type' changes the type of the field 'score' of the record "
        "'Peer'. The table holds NUMERIC, and the file gives VARCHAR. Put the old type "
        "back, or give the field a new name."
    )
    columns = await (await druks_db.connection()).run_sync(read_columns, "changed_type_product")
    assert "notes" not in columns


async def test_druks_refuses_a_field_that_links_another_record_than_before(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "changed_link", TRACKED)

    with pytest.raises(TableChangeError) as refused:
        await load_records(
            manifests,
            druks_db,
            "changed_link",
            TRACKED.replace("{name: team, type: Team}", "{name: team, type: Product}"),
        )

    assert str(refused.value) == (
        "The App file 'changed_link' changes the record that the field 'team' of the "
        "record 'Peer' links. The table links the table 'changed_link_team'. Put the old "
        "record back, or give the field a new name."
    )


async def test_a_table_of_a_turned_off_app_file_belongs_to_no_other_app(
    tmp_path, monkeypatch, manifests, declared_services, druks_db, caplog
):
    vendor = (
        "records:\n  - name: Vendor\n    fields:\n      - {name: name, type: slug, key: true}\n"
    )
    (manifests / "turned_off_more.yaml").write_text(
        APP_FILE.replace("peer_tracker", "turned_off_more") + vendor
    )
    await load_records(manifests, druks_db, "turned_off", TRACKED)
    configuration = tmp_path / "druks.toml"
    configuration.write_text("[apps.turned_off_more]\nenabled = false\n")
    monkeypatch.setenv("DRUKS_CONFIG", str(configuration))
    configure_settings(Settings().model_copy(update={"data_dir": tmp_path}))

    caplog.set_level("INFO", logger="druks.manifests.tables")
    await load_records(manifests, druks_db, "turned_off", TRACKED)

    assert caplog.messages == []


async def test_a_change_that_the_rows_do_not_fit_changes_no_table(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "rows_misfit", TRACKED)
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})

    with pytest.raises(TableChangeError) as refused:
        async with druks_db.begin_nested():
            await load_records(
                manifests,
                druks_db,
                "rows_misfit",
                TRACKED.replace("type: repository, key: true", "type: repository").replace(
                    "{name: stage, type: text}", "{name: stage, type: text, key: true}"
                ),
            )

    assert str(refused.value) == (
        "The rows of the record 'Peer' of the App file 'rows_misfit' do not fit the file: "
        'column "stage" of relation "rows_misfit_peer" contains null values. Change the '
        "rows, or put the file back."
    )
    columns = await (await druks_db.connection()).run_sync(read_columns, "rows_misfit_peer")
    assert (columns["repo"], columns["stage"]) == (("VARCHAR", False), ("VARCHAR", True))


async def test_druks_refuses_a_new_key_of_a_record_that_has_rows(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "new_key", TRACKED)
    await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})

    with pytest.raises(TableChangeError) as refused:
        await load_records(
            manifests,
            druks_db,
            "new_key",
            TRACKED.replace("type: repository, key: true", "type: repository").replace(
                "{name: stage, type: text}", "{name: handle, type: slug, key: true}"
            ),
        )

    assert str(refused.value) == (
        "The App file 'new_key' adds the key 'handle' to the record 'Peer', and the rows "
        "of the record have no value for it. Add the field without 'key', fill it on each "
        "row, then add 'key'."
    )


async def test_init_db_makes_two_records_that_link_each_other(
    manifests, declared_services, druks_db
):
    await load_records(
        manifests,
        druks_db,
        "linked_records",
        TRACKED.replace(
            "{name: name, type: slug, key: true}\n  - name: Product",
            "{name: name, type: slug, key: true}\n      - {name: lead, type: Peer}\n"
            "  - name: Product",
        ),
    )

    connection = await druks_db.connection()
    team = await connection.run_sync(read_columns, "linked_records_team")
    assert team["lead"] == ("INTEGER", True)


async def test_init_db_reads_no_module_named_manifest_of_a_python_app(
    manifests, declared_services, druks_db, monkeypatch
):
    await load_records(manifests, druks_db, "python_neighbour", TRACKED)
    package = get_app("field_notes").package
    own = ModuleType(f"{package}.manifest")
    own.version = "1"
    monkeypatch.setitem(sys.modules, f"{package}.manifest", own)

    await (await druks_db.connection()).run_sync(change_file_tables)


def test_a_wrong_file_stops_init_db_before_any_table_of_an_app_changes(manifests, monkeypatch):
    (manifests / "peer-tracker.yaml").write_text(APP_FILE + "colour: blue\n")
    migrated = []
    monkeypatch.setattr(cli, "run_migrations", migrated.append)
    # These two come first. The tables of Druks hold the files.
    monkeypatch.setattr(cli, "run_core_migrations", lambda url: None)
    monkeypatch.setattr("druks.manifests.commands.read_first_folder", lambda folder: "")
    monkeypatch.setattr(sys, "argv", ["druks", "init-db"])
    monkeypatch.setenv("DRUKS_DATA_DIR", str(manifests.parent))
    # Each run is a new process, which loads the files where it imports the server.
    monkeypatch.delitem(sys.modules, "druks.api.server")
    monkeypatch.setenv("DRUKS_ROLE", "worker")

    with pytest.raises(ManifestError):
        cli.main()

    assert not migrated


@pytest.mark.skipif(
    not os.environ.get("DRUKS_TEST_APP_FILE"),
    reason="DRUKS_TEST_APP_FILE names no App file to load",
)
async def test_init_db_makes_the_tables_of_the_app_file_that_druks_test_app_file_names(
    manifests, declared_services, druks_db
):
    shutil.copy(os.environ["DRUKS_TEST_APP_FILE"], manifests)
    loader.load_installed_apps()
    connection = await druks_db.connection()

    await connection.run_sync(change_file_tables)

    for app in app_registry.all():
        if app.has_app_file:
            assert await connection.run_sync(list_table_changes, app) == ([], [], [], [])


async def test_web_does_not_start_on_a_new_field_and_names_its_column(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "new_field", TRACKED)
    await load_records(
        manifests,
        druks_db,
        "new_field",
        TRACKED.replace("{name: stage, type: text}", "{name: notes, type: text}"),
        change_tables=False,
    )

    with pytest.raises(TableMismatchError) as refused:
        await (await druks_db.connection()).run_sync(check_file_tables)

    assert str(refused.value) == (
        "The tables of the App file 'new_field' do not match the file. `druks init-db` "
        "would add the column 'notes' to the table 'new_field_peer'. To start Druks without "
        "the app, set `enabled = false` under `[apps.new_field]` in druks.toml.\n"
        "Run `druks init-db`, then start Druks again."
    )


async def test_web_does_not_start_on_a_change_that_druks_init_db_refuses(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "refused_type", TRACKED)
    await load_records(
        manifests,
        druks_db,
        "refused_type",
        TRACKED.replace("{name: score, type: number}", "{name: score, type: text}"),
        change_tables=False,
    )

    with pytest.raises(TableMismatchError) as refused:
        await (await druks_db.connection()).run_sync(check_file_tables)

    assert str(refused.value) == (
        "The App file 'refused_type' changes the type of the field 'score' of the record "
        "'Peer'. The table holds NUMERIC, and the file gives VARCHAR. Put the old type "
        "back, or give the field a new name. To start Druks without the app, set "
        "`enabled = false` under `[apps.refused_type]` in druks.toml.\n"
        "Run `druks init-db`, then start Druks again."
    )


async def test_web_starts_when_a_field_left_the_file_and_its_column_is_kept(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "left_field", TRACKED)
    await load_records(
        manifests,
        druks_db,
        "left_field",
        TRACKED.replace("      - {name: website, type: text}\n", ""),
        change_tables=False,
    )

    await (await druks_db.connection()).run_sync(check_file_tables)


async def test_web_starts_when_druks_toml_turns_off_the_app_whose_tables_do_not_match(
    tmp_path, monkeypatch, manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "off_mismatch", TRACKED, change_tables=False)
    configuration = tmp_path / "druks.toml"
    configuration.write_text("[apps.off_mismatch]\nenabled = false\n")
    monkeypatch.setenv("DRUKS_CONFIG", str(configuration))
    configure_settings(Settings().model_copy(update={"data_dir": tmp_path}))
    loader.load_installed_apps()

    await (await druks_db.connection()).run_sync(check_file_tables)


SQUADS = """
records:
  - name: Squad
    fields:
      - {name: name, type: slug, key: true}
      - {name: tags, type: text, many: true}
      - {name: met_at, type: time, many: true}
"""


async def test_a_many_field_with_no_items_holds_an_empty_list(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "empty_lists", SQUADS)
    table = records.Squad.__table__
    time = datetime(2026, 3, 1, 10, tzinfo=UTC)
    await add_row(druks_db, records.Squad, {"name": "left-out"})
    await add_row(druks_db, records.Squad, {"name": "written", "tags": None, "met_at": None})
    emptied = await add_row(
        druks_db, records.Squad, {"name": "emptied", "tags": ["ai"], "met_at": [time]}
    )
    await druks_db.execute(
        update(table).where(table.c.id == emptied).values(tags=None, met_at=None)
    )

    # A read without the column type shows what Postgres holds.
    rows = await druks_db.execute(text("SELECT tags, met_at FROM empty_lists_squad ORDER BY id"))
    assert rows.all() == 3 * [([], [])]


async def test_init_db_gives_an_empty_list_to_each_row_whose_many_field_holds_null(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "null_lists", SQUADS)
    await druks_db.execute(text("ALTER TABLE null_lists_squad ALTER COLUMN tags DROP NOT NULL"))
    await druks_db.execute(
        text(
            "INSERT INTO null_lists_squad (name, tags, met_at) VALUES "
            "('unfilled', NULL, '[]'), ('written', 'null', '[]'), ('filled', '[\"ai\"]', '[]')"
        )
    )
    connection = await druks_db.connection()

    with pytest.raises(TableMismatchError) as refused:
        await connection.run_sync(check_file_tables)
    await connection.run_sync(change_file_tables)

    assert str(refused.value) == (
        "The tables of the App file 'null_lists' do not match the file. `druks init-db` "
        "would let the column 'tags' of the table 'null_lists_squad' take no empty value. "
        "To start Druks without the app, set `enabled = false` under `[apps.null_lists]` "
        "in druks.toml.\nRun `druks init-db`, then start Druks again."
    )
    rows = await druks_db.scalars(text("SELECT tags FROM null_lists_squad ORDER BY id"))
    assert rows.all() == [[], [], ["ai"]]
    columns = await connection.run_sync(read_columns, "null_lists_squad")
    assert columns["tags"] == ("JSONB", False)


async def test_a_new_many_field_gives_an_empty_list_to_each_row_that_exists(
    manifests, declared_services, druks_db
):
    without_tags = SQUADS.replace("      - {name: tags, type: text, many: true}\n", "")
    records = await load_records(manifests, druks_db, "new_list", without_tags)
    await add_row(druks_db, records.Squad, {"name": "core"})

    await load_records(manifests, druks_db, "new_list", SQUADS)

    assert await druks_db.scalar(text("SELECT tags FROM new_list_squad")) == []


async def test_a_write_of_none_over_an_empty_list_changes_no_field(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "unchanged_lists", SQUADS)
    squad = records.Squad
    row_id = await add_row(druks_db, squad, {"name": "core"})

    changed = await squad.update_row(druks_db, row_id, {"tags": None, "met_at": None})

    assert changed == {}


SIGHTINGS = """
records:
  - name: Squad
    fields:
      - {name: name, type: slug, key: true}
      - {name: sightings, type: Sighting, many: true}
  - name: Sighting
    fields:
      - {name: place, type: text}
      - {name: tags, type: text, many: true}
workflows:
  - name: look_around
    record: Squad
    steps:
      - name: look
        run: look
        outputs:
          - name: sightings
"""


async def test_a_save_that_leaves_out_a_list_keeps_the_same_rows_of_a_record_with_no_key(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "kept_sightings", SIGHTINGS)
    squad = records.Squad
    squad_id = await add_row(druks_db, squad, {"name": "core"})
    await add_row(druks_db, records.Sighting, {"place": "Oslo", "_squad_id": squad_id})

    counts = await squad.save_rows(
        druks_db,
        squad_id,
        squad.record.fields_by_name["sightings"],
        [{"place": "Oslo"}],
        original=[],
        changed=Changes(),
        failure="The step 'look'",
    )

    assert counts == {"removed": 0, "added": 0, "updated": 0}


WORK = """
  - name: score_peer
    record: Peer
    steps:
      - name: look
        instruction: scout
  - name: sweep
    steps:
      - name: collect
        run: "true"
instructions:
  - name: scout
    description: Reads the repository of a peer.
    prompt: Read {{ record.repo }}.
    outputs:
      - name: stage
      - name: score
      - name: tags
        optional: true
      - name: active
      - name: due
      - name: features
      - name: rank
        type: number
        minimum: 1
        maximum: 5
      - name: summary
        type: text
        maxLength: 20
      - name: headline
        type: text
        value: "{{ record.repo }}"
"""
ANSWER = {
    "stage": "known",
    "score": 12,
    "tags": None,
    "active": True,
    "due": datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
    "features": [{"title": "Boards"}],
    "rank": 2.5,
    "summary": "Ships fast.",
}


def test_each_instruction_and_each_workflow_of_an_app_file_is_in_the_registry(
    manifests, declared_services
):
    (manifests / "work.yaml").write_text(APP_FILE.replace("peer_tracker", "work") + RECORDS + WORK)

    declare_gmail()

    loader.load_installed_apps()

    scout = get_instruction("work.scout")
    assert (scout.prompt_text, scout.description) == (
        "Read {{ record.repo }}.",
        "Reads the repository of a peer.",
    )
    assert (scout.include_plugins, scout.include_mcp) == (False, None)
    assert scout.browser_client == BrowserClient.PINCHTAB
    assert {workflow.kind for workflow in get_app("work").workflows.all()} == {
        "work.compare_peer",
        "work.score_peer",
        "work.sweep",
    }
    peer = sys.modules["druks_manifest_work.manifest"].Peer
    assert get_workflow("work.score_peer").subject is peer
    assert not get_workflow("work.sweep").subject
    assert get_app("work").subjects() == [peer]


WORKFLOW_FILE = """
apiVersion: druks/v1
kind: Workflow
name: osv-scan-dependencies
runs:
  onDemand: true
instructions:
  - name: triage
    prompt: Sort the findings of the scan.
    outputs:
      - name: summary
        type: text
steps:
  - name: triage
    instruction: triage
"""


def test_a_workflow_file_is_a_workflow_of_the_installation(manifests):
    (manifests / "osv-scan-dependencies.yaml").write_text(
        WORKFLOW_FILE.replace("onDemand: true", 'onDemand: true\n  onSchedule: "0 0 1 1 *"')
    )

    loader.load_installed_apps()

    workflow = get_workflow("osv-scan-dependencies")
    triage = get_instruction("osv-scan-dependencies.triage")
    assert (workflow.app, triage.app) == (None, None)
    assert workflow.every == "0 0 1 1 *"
    assert triage.prompt_text == "Sort the findings of the scan."
    assert workflow in iter_workflows()
    assert triage in iter_instructions()


def test_an_app_file_can_set_browser_options_without_declaring_a_site(manifests):
    (manifests / "peer-tracker.yaml").write_text(
        APP_FILE
        + """
instructions:
  - name: read_inbox
    prompt: Read the inbox.
    browser: {headless: true, readOnly: true}
"""
    )

    loader.load_installed_apps()

    instruction = get_instruction("peer_tracker.read_inbox")
    assert instruction.browser_client == BrowserClient.PINCHTAB
    assert instruction.browser.headless and instruction.browser.read_only
    assert not get_app("peer_tracker").browser_sessions.all()


SERVICE_FILE = """
apiVersion: druks/v1
kind: Service
name: mailgun
description: Sends the email of an app.
host: api.mailgun.net
secrets:
  - name: api_key
    label: API key
    help: Create a key in the Mailgun dashboard.
"""

STEP_FILE = """
apiVersion: druks/v1
kind: Step
name: mailgun-send-email
secrets: [mailgun.api_key]
run: curl https://api.mailgun.net/emails
"""


def test_a_service_file_is_a_service_with_a_secret_field_on_its_card(manifests, declared_services):
    (manifests / "mailgun.yaml").write_text(SERVICE_FILE)

    loader.load_installed_apps()

    service = service_registry.get("mailgun")
    assert (service.host, service.description) == ("api.mailgun.net", "Sends the email of an app.")
    keys = ("name", "label", "help", "type")
    assert [{key: field[key] for key in keys} for field in service.connect_fields()] == [
        {
            "name": "api_key",
            "label": "API key",
            "help": "Create a key in the Mailgun dashboard.",
            "type": "secret",
        }
    ]


MAILER = """
apiVersion: druks/v1
kind: App
name: mailer
workflows:
  - name: send
    runs:
      onDemand: true
    steps:
      - {name: send, uses: say-hello-once}
"""
HELLO_STEP = """
apiVersion: druks/v1
kind: Step
name: say-hello-once
run: echo hello
"""


def test_a_change_to_a_step_file_changes_the_fingerprint_of_a_workflow_that_uses_it(manifests):
    (manifests / "mailer.yaml").write_text(MAILER)
    fingerprints = []
    for step_file in (HELLO_STEP, HELLO_STEP, HELLO_STEP.replace("echo hello", "echo bye")):
        (manifests / "say-hello-once.yaml").write_text(step_file)
        loader.load_installed_apps()
        fingerprints.append(get_app("mailer").workflows.get("mailer.send")._fingerprint)

    assert fingerprints[0] == fingerprints[1] != fingerprints[2]


def test_overlap_changes_the_fingerprint_of_a_workflow_and_a_file_with_no_overlap_keeps_its_own(
    manifests,
):
    sweep = WORKFLOW_FILES["nightly-sweep-repos.yaml"]
    fingerprints = []
    for overlap in ("", "runs: {overlap: true}\n", "runs: {overlap: false}\n"):
        (manifests / "nightly-sweep-repos.yaml").write_text(sweep + overlap)
        loader.load_installed_apps()
        fingerprints.append(get_workflow("nightly-sweep-repos")._fingerprint)

    # A run keeps the fingerprint of its file from its start. A key of the format that the
    # file does not have must not change it, or each such run meets a changed file.
    assert fingerprints[0] == "9bd90f70d7d04554033e85dab56d3e505dbb40c39f28bf32735acf70870bbf2e"
    assert len(set(fingerprints)) == 3


def test_a_fact_of_a_service_file_is_a_text_field_on_its_card(manifests, declared_services):
    fact = "facts:\n  - name: domain\n    label: Sending domain\n"
    (manifests / "mailgun.yaml").write_text(SERVICE_FILE + fact)

    loader.load_installed_apps()

    fields = service_registry.get("mailgun").connect_fields()
    assert [(field["name"], field["label"], field["type"]) for field in fields] == [
        ("api_key", "API key", "secret"),
        ("domain", "Sending domain", "str"),
    ]


async def test_an_admin_connects_a_service_file_on_its_card(
    manifests, declared_services, druks_client
):
    (manifests / "mailgun.yaml").write_text(SERVICE_FILE)
    loader.load_installed_apps()

    saved = await druks_client.post("/api/services/mailgun", json={"api_key": "re_123"})

    assert saved.status_code == 200
    cards = (await druks_client.get("/api/services")).json()
    [card] = [card for card in cards if card["slug"] == "mailgun"]
    assert card["connected"]


WATCHER_FILE = """
apiVersion: druks/v1
kind: Watcher
name: mailgun-watch-bounces
watches: mailgun
runs:
  onSchedule: "0 0 1 1 *"
emits:
  name: mailgun.bounced
  fields: [address]
run: |
  async def poll(mailgun, position):
      return position, []
"""


def test_the_check_accepts_the_folder_again_after_the_load(manifests, declared_services):
    (manifests / "mailgun.yaml").write_text(SERVICE_FILE)
    (manifests / "mailgun-send-email.yaml").write_text(STEP_FILE)
    (manifests / "mailgun-watch-bounces.yaml").write_text(WATCHER_FILE)
    loader.load_installed_apps()

    check_manifests([], installation=manifests)


ORDERS_FILE = """
apiVersion: druks/v1
kind: Service
name: acme_orders
host: orders.acme.example
secrets:
  - name: api_key
    label: API key
    header: X-Api-Key
  - name: partner_token
    label: Partner token
    help: Paste Bearer, a space and the token.
    header: Authorization
  - name: signing_secret
    label: Signing secret
"""
CARD = {"api_key": "AKs8/r+Q2w==", "partner_token": "Bearer tok-1", "signing_secret": "sign-1"}


@pytest.fixture
async def orders(manifests, declared_services, druks_db, monkeypatch):
    """The order API of the Service file acme_orders, whose card holds CARD. ``client``
    is the client of the service, and each of its requests takes the next of
    ``answers``."""
    (manifests / "acme-orders.yaml").write_text(ORDERS_FILE)
    loader.load_installed_apps()
    await connect_service("acme_orders", identity={}, secrets=CARD)
    fake = SimpleNamespace(requests=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return fake.answers.pop(0)

    async def handle_async_request(self, request):
        return await httpx.MockTransport(handle).handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    fake.client = await service_registry.get("acme_orders").get_client()
    return fake


async def test_the_client_of_a_service_file_sends_each_secret_alone_in_the_header_it_names(
    orders,
):
    orders.answers = [httpx.Response(200, json={"cursor": "c2", "orders": []})]

    page = await orders.client.request("GET", "/orders", params={"after": "c1"})

    assert page == {"cursor": "c2", "orders": []}
    [request] = orders.requests
    assert str(request.url) == "https://orders.acme.example/orders?after=c1"
    # The signing secret names no header, so no header holds it.
    assert {name: value for name, value in request.headers.items() if value in CARD.values()} == {
        "x-api-key": "AKs8/r+Q2w==",
        "authorization": "Bearer tok-1",
    }


async def test_a_refusal_names_the_request_and_the_answer_and_hides_each_secret_it_quotes(
    orders,
):
    # The API quotes the partner token with no "Bearer".
    orders.answers = [httpx.Response(401, text="Neither AKs8/r+Q2w== nor tok-1 is a key.")]

    with pytest.raises(ServiceFileError) as refused:
        await orders.client.request("GET", "/orders")

    assert str(refused.value) == (
        "acme_orders answered GET https://orders.acme.example/orders with HTTP 401: "
        "Neither <redacted> nor <redacted> is a key."
    )


async def test_an_error_inside_the_block_of_an_open_answer_stays_as_it_is(orders):
    orders.answers = [httpx.Response(200, text="rows")]
    failure = httpx.ConnectError("The other API is down.")

    with pytest.raises(httpx.ConnectError) as raised:
        async with orders.client.stream("GET", "/export"):
            raise failure

    assert raised.value is failure


async def test_a_card_that_lacks_a_secret_of_a_header_gives_no_client_and_says_what_to_paste(
    manifests, declared_services, druks_db
):
    (manifests / "acme-orders.yaml").write_text(ORDERS_FILE)
    loader.load_installed_apps()
    # An admin connected the card before the file named the partner token.
    await connect_service("acme_orders", identity={}, secrets={"api_key": "AKs8/r+Q2w=="})

    with pytest.raises(ServiceNotConnectedError) as refused:
        await service_registry.get("acme_orders").get_client()

    assert str(refused.value) == (
        "The card of acme_orders has no 'partner_token', which its Service file names. "
        "Paste it in Settings → Connections."
    )


async def test_a_request_that_does_not_reach_the_api_names_only_the_kind_of_the_error(
    orders, monkeypatch
):
    async def fail(self, request):
        # h11 quotes a header value that it refuses, such as a key pasted with a newline.
        raise httpx.LocalProtocolError(f"Illegal header value b'{CARD['api_key']}\\n'")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)

    with pytest.raises(ServiceFileError) as refused:
        await orders.client.request("GET", "/orders")

    assert str(refused.value) == (
        "Druks could not reach acme_orders for GET https://orders.acme.example/orders: "
        "LocalProtocolError. Check the host of the Service file and the secrets of its card."
    )
    # DBOS logs the error of a poll that it tries again with its traceback and causes.
    assert CARD["api_key"] not in "".join(traceback.format_exception(refused.value))


async def test_an_account_on_no_team_can_use_the_workflow_of_a_workflow_file(manifests, druks_db):
    (manifests / "osv-scan-dependencies.yaml").write_text(WORKFLOW_FILE)
    loader.load_installed_apps()
    await Account.get_or_create(druks_db, "admin@example.com")
    outsider = await Account.get_or_create(druks_db, "op@example.com")
    await Team.create(druks_db, name="Notes", member_ids=[], apps=["field_notes"])

    workflows = [workflow.kind for workflow in await outsider.list_usable_workflows()]

    assert "osv-scan-dependencies" in workflows
    assert not [kind for kind in workflows if kind.startswith("field_notes.")]


async def test_an_account_that_is_no_admin_reads_a_run_of_a_workflow_file(
    manifests, druks_db, tmp_path
):
    (manifests / "osv-scan-dependencies.yaml").write_text(WORKFLOW_FILE)
    loader.load_installed_apps()
    await Account.get_or_create(druks_db, "admin@example.com")
    run = await seed_run(druks_db, kind="osv-scan-dependencies")
    call = await seed_call(druks_db, run, "osv-scan-dependencies.triage")
    await Artifact.record(
        druks_db,
        call_dir=call.call_dir,
        call_id=call.id,
        kind="markdown",
        title="Findings",
        content="No finding.",
        event={},
    )
    artifact = await Artifact.get_for_call(druks_db, call.id)
    # configure_app_for_test sends each request as op@example.com, who is no admin.
    client = TestClient(configure_app_for_test(settings=make_settings(tmp_path)))

    requests = [
        client.get(f"/api/runs/{run.id}"),
        client.get(f"/api/agent-calls/{call.id}"),
        client.get(f"/api/transcripts/{call.id}/files"),
        client.get(f"/api/artifacts/{artifact.id}"),
    ]

    assert [response.status_code for response in requests] == [200] * 4
    assert (await get_run_card(run)).title == "Osv scan dependencies"


def test_the_contract_of_an_instruction_takes_the_types_and_the_limits_of_its_outputs(
    manifests, declared_services
):
    (manifests / "answers.yaml").write_text(
        APP_FILE.replace("peer_tracker", "answers") + RECORDS + WORK
    )

    declare_gmail()

    loader.load_installed_apps()

    contract = get_instruction("answers.scout").contract
    assert contract.model_validate(ANSWER).model_dump() == ANSWER
    # The agent reads the limits in the schema, so each one is a word of JSON Schema.
    assert contract.model_json_schema()["properties"]["rank"]["anyOf"] == [
        {"type": "integer", "minimum": 1, "maximum": 5},
        {"type": "number", "minimum": 1, "maximum": 5},
    ]


INPUTS = """
workflows:
  - name: plan
    inputs:
      - {name: from, type: text}
      - {name: subject, type: text}
      - {name: depth, type: number, optional: true, default: 3}
      - name: brief
        fields:
          - {name: model_config, type: text}
    steps:
      - {name: work, run: "true"}
"""


def test_druks_loads_an_app_file_with_each_shape_of_the_format(manifests, declared_services):
    shutil.copy(Path(__file__).parent / "vendor-review.yaml", manifests)
    shutil.copy(Path(__file__).parent / "mailgun.yaml", manifests)

    loader.load_installed_apps()

    contract = get_instruction("vendor_review.settings").contract
    answer = {"verdicts": [{"plan_code": "team", "fit": "good", "note": None}], "copy": "# Fit"}
    assert contract.model_validate(answer).model_dump(mode="json") == answer
    # A row of an output with ``writes`` holds its key and the fields that it names.
    tiered = get_instruction("vendor_review.tier_plans").contract.model_json_schema()
    assert list(tiered["$defs"]["plans"]["properties"]) == ["code", "tier"]
    assert callable(get_app("vendor_review").settings)


PYTHON_APP_FILE = """
apiVersion: druks/v1
kind: App
name: vendor_review
records:
  - name: Plan
    fields:
      - {name: code, type: slug, key: true}
"""


@pytest.fixture
def python_app(manifests):
    """An App file with the package vendor_review_code beside the tests."""
    (manifests / "vendor-review.yaml").write_text(PYTHON_APP_FILE + "python: vendor_review_code\n")
    yield
    for name in [name for name in sys.modules if name.startswith("vendor_review_code")]:
        del sys.modules[name]


async def test_the_page_of_the_python_package_at_its_root_is_the_home_page_of_the_app(
    python_app,
):
    loader.load_installed_apps()

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/vendor_review/pages")).json()

    assert page["description"] == "Each row of vendor_review_plan."


def test_a_workflow_of_the_python_package_belongs_to_the_app_of_the_file(python_app):
    loader.load_installed_apps()

    get_app("vendor_review").discover()

    assert get_workflow("vendor_review.compare").app == "vendor_review"


@pytest.mark.parametrize(
    ("python", "part", "refusal"),
    [
        (
            "absent_code",
            None,
            "'absent_code' names no installed package. Install the package, or remove 'python'.",
        ),
        (
            "broken_code",
            "services.py",
            "The package 'broken_code' has a 'services' module. Each service is its own "
            "package or a Service file. Move the service out of the package.",
        ),
        (
            "broken_code",
            "models.py",
            "The package 'broken_code' has a 'models' module. The App file makes the tables "
            "of the app. Make each table a record of the file.",
        ),
        (
            "broken_code",
            "manifest.py",
            "The package 'broken_code' has a 'manifest' module. Druks makes "
            "'broken_code.manifest' with the classes of the file. Give the module another name.",
        ),
        (
            "broken_code",
            "migrations",
            "The package 'broken_code' has a 'migrations' folder. The App file makes the "
            "tables of the app. Remove the folder.",
        ),
        (
            "broken_code.reports",
            None,
            "'broken_code.reports' is not the name of a top-level package. Name one "
            "installed package with no dot, such as acme_reports.",
        ),
    ],
)
def test_the_check_refuses_a_python_package_that_an_app_file_cannot_use(
    manifests, tmp_path, monkeypatch, python, part, refusal
):
    package = tmp_path / "packages" / "broken_code"
    package.mkdir(parents=True)
    # The check runs no code of the package.
    (package / "__init__.py").write_text("raise RuntimeError('The check imported the app.')\n")
    if part == "migrations":
        (package / part).mkdir()
    elif part:
        (package / part).touch()
    monkeypatch.syspath_prepend(tmp_path / "packages")
    path = manifests / "vendor-review.yaml"
    path.write_text(PYTHON_APP_FILE + f"python: {python}\n")

    with pytest.raises(ManifestError) as refused:
        loader.load_installed_apps()

    assert str(refused.value) == f"{path.name}: python: {refusal}"


def test_the_input_of_a_workflow_takes_any_name_and_fills_no_default(manifests):
    (manifests / "inputs.yaml").write_text(APP_FILE.replace("peer_tracker", "inputs") + INPUTS)
    loader.load_installed_apps()
    model = get_workflow("inputs.plan")._run_input_model
    given = {"from": "Ana", "subject": "Plans", "brief": {"model_config": "x"}}

    assert model.model_validate(given).model_dump(mode="json") == given | {"depth": None}


NAMES = """
instructions:
  - name: discover
    prompt: Look.
    outputs:
      - {name: copy, type: text}
workflows:
  - name: plan
    steps:
      - {name: look, instruction: discover}
"""


def test_an_instruction_and_an_output_take_the_name_of_an_attribute_of_python(manifests):
    (manifests / "names.yaml").write_text(APP_FILE.replace("peer_tracker", "names") + NAMES)
    loader.load_installed_apps()
    answer = {"copy": "Ships fast."}

    contract = get_instruction("names.discover").contract
    assert contract.model_validate(answer).model_dump(mode="json") == answer
    assert callable(get_app("names").discover)


def test_a_text_output_with_no_max_length_takes_the_length_of_its_type(manifests):
    (manifests / "lengths.yaml").write_text(
        APP_FILE.replace("peer_tracker", "lengths")
        + textwrap.dedent("""
            instructions:
              - name: write
                prompt: Write.
                outputs:
                  - {name: note, type: text}
                  - {name: report, type: markdown}
                  - {name: repo, type: repository}
                  - {name: title, type: text, maxLength: 20}
            """)
    )
    loader.load_installed_apps()
    properties = get_instruction("lengths.write").contract.model_json_schema()["properties"]

    assert {name: value["maxLength"] for name, value in properties.items()} == {
        "note": 2000,
        "report": 64000,
        "repo": 140,
        "title": 20,
    }


def test_an_instruction_with_skills_and_no_prompt_follows_its_skills(manifests):
    (manifests / "pricing.yaml").write_text(
        APP_FILE.replace("peer_tracker", "pricing")
        + textwrap.dedent("""
            instructions:
              - name: price
                skills: [pricing-research, tables]
                outputs:
                  - {name: summary, type: text}
            """)
    )
    loader.load_installed_apps()

    assert get_instruction("pricing.price").prompt_text == (
        "Follow the skills pricing-research, tables. Give the answer that the schema asks for."
    )


NOTE_RECORD = """
records:
  - name: Note
    fields:
      - {name: title, type: text, key: true, editable: true}
"""


async def test_a_record_can_take_the_name_of_a_subject_of_an_installed_python_app(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "notebook", NOTE_RECORD)
    row_id = await add_row(druks_db, records.Note, {"title": "Draft"})
    row = await druks_db.get(records.Note, row_id)
    note = await Note.create(body="Fan noise on rack 3.")

    assert (records.Note.__tablename__, Note.__tablename__) == ("notebook_note", "field_notes_note")
    assert row.identity == {"app": "notebook", "type": "note", "id": row_id}
    assert note.identity == {"app": "field_notes", "type": "note", "id": note.id}


def test_an_app_cannot_serve_its_record_and_a_subject_of_another_app_with_the_same_type(
    manifests, tmp_path, monkeypatch
):
    package = tmp_path / "notebook_code"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "workflows.py").write_text(
        textwrap.dedent("""
            from druks.workflows import Workflow
            from druks_field_notes.models import Note


            class File(Workflow):
                subject = Note

                async def run(self) -> None:
                    pass
        """)
    )
    monkeypatch.syspath_prepend(tmp_path)
    (manifests / "notebook.yaml").write_text(
        APP_FILE.replace("peer_tracker", "notebook_pages")
        + NOTE_RECORD
        + f"python: {package.name}\n"
    )
    loader.load_installed_apps()
    app = get_app("notebook_pages")

    try:
        app.discover()
        with pytest.raises(AppSubjectContractError) as refused:
            app.subjects_by_type()
    finally:
        for module in [module for module in sys.modules if module.startswith(package.name)]:
            del sys.modules[module]

    assert str(refused.value) == (
        "app 'notebook_pages' serves two subjects of the type 'note': Note of "
        "druks_field_notes.models and notebook_pages_Note of notebook_code.manifest. An app "
        "serves one subject of each type. Rename one class, or use one class for both."
    )


SHELVES = """
records:
  - name: Shelf
    fields:
      - {name: code, type: slug, key: true}
      - {name: books, type: Book, many: true}
      - {name: label, type: text}
  - name: Book
    fields:
      - {name: title, type: text, key: true}
      - {name: stage, choices: [new, read], editable: true}
      - {name: due, type: time}
      - {name: shelf, type: Shelf, editable: true}
  - name: Loan
    fields:
      - {name: reader, type: slug, key: true}
      - {name: book, type: Book}
workflows:
  - name: read_book
    record: Book
    runs:
      onRecordAdd: true
      onDemand: true
    needs: [shelf.label]
    inputs:
      - {name: stage, type: text, optional: true, default: new}
      - {name: due, optional: true, default: "2026-12-02T10:00:00+00:00"}
      - {name: shelf, optional: true}
    steps:
      - {name: read, run: "true"}
  - name: sort_shelf
    record: Shelf
    runs:
      onDemand: true
    needs: [books]
    steps:
      - {name: sort, run: "true"}
  - name: count_shelves
    runs:
      onDemand: true
    needs: [floor]
    inputs:
      - {name: floor, type: text, optional: true}
    steps:
      - {name: count, run: "true"}
"""


def mount_app_files(account=None) -> FastAPI:
    """The web app with each loaded app, called by ``account``, or else by an admin."""
    api = FastAPI()
    api.add_exception_handler(RowRefusedError, _row_refused_handler)
    api.include_router(workflows_router)
    loader.load(api)
    api.dependency_overrides[current_account] = lambda: account or Account(role=Role.ADMIN)
    return api


async def test_an_add_makes_one_row_and_a_second_add_of_its_key_is_refused(
    manifests, druks_db, declared_services
):
    # Each test takes an app name of its own, because Python keeps a class after the test.
    vendors = (Path(__file__).parent / "vendor-review.yaml").read_text()
    (manifests / "vendor-adds.yaml").write_text(vendors.replace("vendor_review", "vendor_adds"))
    shutil.copy(Path(__file__).parent / "mailgun.yaml", manifests)
    loader.load_installed_apps()
    connection = await druks_db.connection()
    await connection.run_sync(change_file_tables)
    vendor = {"repo": "getdruks/druks", "subject": "tools"}

    async with asgi_client(mount_app_files()) as client:
        added = await client.post("/api/apps/vendor_adds/actions/records/vendor/add", json=vendor)
        again = await client.post("/api/apps/vendor_adds/actions/records/vendor/add", json=vendor)

    table = sys.modules["druks_manifest_vendor_adds.manifest"].Vendor.__table__
    rows = (await druks_db.execute(select(table.c.id, table.c.repo))).all()
    assert added.status_code == 201
    assert rows == [(added.json()["id"], "getdruks/druks")]
    assert added.json()["key"] == "getdruks/druks"
    assert added.json()["message"] == "**getdruks/druks** added."
    assert again.status_code == 409
    [issue] = again.json()["detail"]
    assert issue["loc"] == ["body", "repo"]
    assert issue["msg"] == "A Vendor with this Repo exists. Give another Repo."


async def test_an_add_refuses_a_value_outside_the_choices_and_makes_no_row(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "add_choices", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(
            "/api/apps/add_choices/actions/records/book/add",
            json={"title": "Dune", "stage": "lost"},
        )

    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"] == ["body", "stage"]
    assert not (await druks_db.scalars(select(records.Book.__table__.c.title))).all()


async def test_the_rows_below_a_row_keep_their_order_after_a_write(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "rows_below", SHELVES)
    shelf = await add_row(druks_db, records.Shelf, {"code": "top"})
    books = [
        await add_row(druks_db, records.Book, {"title": title, "_shelf_id": shelf})
        for title in ("Dune", "Emma", "Ubik")
    ]
    await records.Book.update_row(druks_db, books[0], {"title": "Dune Messiah"})

    below = await (await druks_db.get(records.Shelf, shelf)).list_descendants(None)

    assert [row.id for row in below] == books


async def test_a_row_added_with_a_link_joins_the_list_of_the_linked_row(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "add_links", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        shelf = await client.post(
            "/api/apps/add_links/actions/records/shelf/add", json={"code": "a1"}
        )
        await client.post(
            "/api/apps/add_links/actions/records/book/add", json={"title": "Dune", "shelf": "a1"}
        )

    table = records.Book.__table__
    book = (await druks_db.execute(select(table.c.shelf, table.c["_shelf_id"]))).one()
    assert tuple(book) == (shelf.json()["id"], shelf.json()["id"])


async def test_an_add_refuses_a_link_whose_key_names_no_row(manifests, declared_services, druks_db):
    await load_records(manifests, druks_db, "add_unknown_link", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(
            "/api/apps/add_unknown_link/actions/records/book/add",
            json={"title": "Dune", "shelf": "b2"},
        )
        empty = await client.post(
            "/api/apps/add_unknown_link/actions/records/book/add",
            json={"title": "Dune", "shelf": ""},
        )

    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "'shelf' gives the key 'b2', and it names no row of 'Shelf'. Give the key of one row."
    )
    # The shelf is an input that is not required, so an empty text is no shelf.
    assert empty.status_code == 201


# Pydantic warns when it writes a default that it did not convert.
@pytest.mark.filterwarnings("error::UserWarning")
async def test_a_field_that_the_add_leaves_out_takes_the_default_of_its_input(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "add_default", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        await client.post("/api/apps/add_default/actions/records/book/add", json={"title": "Dune"})

    table = records.Book.__table__
    book = (await druks_db.execute(select(table.c.stage, table.c.due))).one()
    assert tuple(book) == ("new", datetime(2026, 12, 2, 10, tzinfo=UTC))


MAILBOXES = """
records:
  - name: Mailbox
    labelPlural: Mailboxes
    fields:
      - {name: account, type: gmail, key: true}
      - {name: label, type: text, editable: true}
workflows:
  - name: sort_mail
    record: Mailbox
    runs:
      onDemand: true
    steps:
      - {name: sort, run: "true"}
"""


async def sign_in_to_gmail(session, account, email, *, sub="1"):
    """Connect ``account`` to Gmail as ``email``, and give the id of the sign-in."""
    connection = await VaultSecret.connect(
        session,
        Audience.service("gmail"),
        account_id=account.id,
        refresh_token="refresh-token",
        scopes=[],
        identity={"sub": sub, "email": email},
    )
    return connection.id


async def load_mailboxes(manifests, session, name):
    """Load the App file ``name`` with ``MAILBOXES``, and give two accounts: Ana, signed
    in to Gmail as ana@example.com, and Bo, signed in as bo@example.com."""
    await load_records(manifests, session, name, MAILBOXES)
    ana = await Account.get_or_create(session, "ana@example.com")
    bo = await Account.get_or_create(session, "bo@example.com")
    await sign_in_to_gmail(session, ana, "Ana@Example.com")
    await sign_in_to_gmail(session, bo, "bo@example.com", sub="2")
    return ana, bo


@contextlib.asynccontextmanager
async def call_as(account, conversation=None):
    """A client of the web app that ``account`` calls, as the request of a person sets it."""
    token = current_account_id.set(account.id)
    try:
        async with asgi_client(mount_app_files(account)) as client:
            if conversation:
                client.headers[CONVERSATION_HEADER] = conversation.id
            yield client
    finally:
        current_account_id.reset(token)


GUEST_SHELVES = SHELVES.replace(
    "    fields:\n", "    fields:\n      - {name: patron, type: guest}\n", 2
)


@pytest.fixture
async def guest_call(druks_db):
    account = await Account.create_for_bot(druks_db, AccountKind.BOT)
    call = Conversation(account=account, source=ConversationSource.CALL, user_id="call-1")
    druks_db.add(call)
    await druks_db.flush()
    return call


async def test_an_add_takes_the_guest_from_the_call_and_a_step_reads_it_as_text(
    manifests, declared_services, druks_db, guest_call
):
    records = await load_records(manifests, druks_db, "guest_add", GUEST_SHELVES)
    async with call_as(guest_call.account, guest_call) as client:
        added = await client.post(
            "/api/apps/guest_add/actions/records/book/add",
            json={"title": "Dune", "patron": "other"},
        )

    book = records.Book
    row = await book.read_fields(druks_db, added.json()["id"])
    assert row["patron"] == guest_call.user_id


async def test_a_guest_lists_only_their_rows_before_the_page_limit(
    manifests, declared_services, druks_db, guest_call
):
    records = await load_records(manifests, druks_db, "guest_list", GUEST_SHELVES)
    shelves = "/api/apps/guest_list/actions/records/shelf"
    await add_row(druks_db, records.Shelf, {"code": "own", "patron": guest_call.user_id})
    await add_row(druks_db, records.Shelf, {"code": "other", "patron": "call-2"})
    operator = await Account.get_or_create(druks_db, "ana@example.com")
    async with call_as(operator) as client:
        await client.post(f"{shelves}/add", json={"code": "team", "patron": guest_call.user_id})
        team = await client.get(shelves)
    async with call_as(guest_call.account, guest_call) as client:
        page = await client.get(shelves, params={"limit": 1})

    assert [row["fields"]["patron"] for row in team.json()["rows"]] == [None, "call-2", "call-1"]
    assert [row["key"] for row in page.json()["rows"]] == ["own"]
    assert not page.json()["next_cursor"]


async def test_a_call_and_a_message_from_the_same_phone_have_one_guest(
    manifests, declared_services, druks_db, guest_call
):
    await load_records(manifests, druks_db, "guest_phone", GUEST_SHELVES)
    guest_call.user_phone = "+15550100101"
    number = await Account.create_for_bot(druks_db, AccountKind.BOT)
    chat = Conversation(
        account=number,
        source=ConversationSource.WHATSAPP,
        user_id="ana@lid",
        user_phone=guest_call.user_phone,
    )
    druks_db.add(chat)
    await druks_db.flush()
    shelves = "/api/apps/guest_phone/actions/records/shelf"

    async with call_as(guest_call.account, guest_call) as client:
        await client.post(f"{shelves}/add", json={"code": "top"})
    async with call_as(number, chat) as client:
        page = await client.get(shelves)

    assert [row["key"] for row in page.json()["rows"]] == ["top"]


async def test_another_guests_row_and_a_row_with_no_guest_answer_as_an_unknown_row(
    manifests, declared_services, druks_db, guest_call
):
    records = await load_records(manifests, druks_db, "guest_rows", GUEST_SHELVES)
    other = await add_row(druks_db, records.Book, {"title": "Dune", "patron": "call-2"})
    team = await add_row(druks_db, records.Book, {"title": "Home"})
    async with call_as(guest_call.account, guest_call) as client:
        for row_id in (other, team):
            book = f"/api/apps/guest_rows/actions/records/book/{row_id}"
            edit = await client.patch(f"{book}/edit", json={"stage": "read"})
            start = await client.post(f"{book}/workflows/read_book/start")
            remove = await client.delete(book)

            for answer in (edit, start, remove):
                assert answer.status_code == 404
                assert answer.json()["detail"] == (
                    f"Druks has no Book with the id {row_id}. Give the id of a row."
                )


async def test_a_guest_cannot_use_any_action_on_a_record_without_a_guest_field(
    manifests, declared_services, druks_db, guest_call
):
    records = await load_records(manifests, druks_db, "guest_closed", SHELVES)
    row = await add_row(druks_db, records.Book, {"title": "Dune"})
    books = "/api/apps/guest_closed/actions/records/book"
    async with call_as(guest_call.account, guest_call) as client:
        answers = [
            await client.get(books),
            await client.post(f"{books}/add", json={"title": "Home"}),
            await client.patch(f"{books}/{row}/edit", json={"stage": "read"}),
            await client.post(f"{books}/{row}/workflows/read_book/start"),
            await client.delete(f"{books}/{row}"),
        ]

    assert [answer.status_code for answer in answers] == [403] * 5


async def test_a_guest_cannot_start_a_workflow_without_a_record(
    manifests, declared_services, druks_db, guest_call
):
    await load_records(manifests, druks_db, "guest_start", SHELVES)
    async with call_as(guest_call.account, guest_call) as client:
        answer = await client.post(
            "/api/apps/guest_start/actions/workflows/count_shelves/start", json={"floor": "two"}
        )

    assert answer.status_code == 403


async def test_a_guest_needs_a_conversation_with_a_person(
    manifests, declared_services, druks_db, guest_call
):
    await load_records(manifests, druks_db, "guest_chat", SHELVES)
    chat = await Conversation.create(druks_db, account_id=guest_call.account_id)
    books = "/api/apps/guest_chat/actions/records/book"

    async with call_as(guest_call.account) as client:
        outside = await client.get(books)
        empty = await client.get(books, headers={CONVERSATION_HEADER: chat.id})

    assert outside.status_code == empty.status_code == 409


async def test_a_numbers_admin_cannot_act_as_a_guest_of_the_number(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "guest_admin", GUEST_SHELVES)
    admin = await Account.create_for_bot(druks_db, AccountKind.BOT_ADMIN)
    number = await Account.create_for_bot(druks_db, AccountKind.BOT)
    connection = await VaultSecret.store(
        druks_db, SecretKind.SESSION, WAHA_AUDIENCE, secrets={}, account_id=number.id
    )
    chat = Conversation(
        account=number, connection=connection, source=ConversationSource.WHATSAPP, user_id="ana"
    )
    admin_chat = Conversation(
        account=admin, connection=connection, source=ConversationSource.WHATSAPP, user_id="admin"
    )
    druks_db.add_all([chat, admin_chat])
    await druks_db.flush()

    async with call_as(admin, chat) as client:
        answer = await client.get("/api/apps/guest_admin/actions/records/book")
        own = await client.get(
            "/api/apps/guest_admin/actions/records/book",
            headers={CONVERSATION_HEADER: admin_chat.id},
        )

    assert answer.status_code == 404
    assert own.status_code == 200


async def test_a_guest_cannot_name_another_guests_row_by_key(
    manifests, declared_services, druks_db, guest_call
):
    workflow = """
  - name: compare
    record: Book
    runs: {onDemand: true}
    inputs:
      - {name: other, type: Shelf}
      - {name: options, fields: [{name: alternative, type: Shelf}], optional: true}
    steps: [{name: check, run: "true"}]
"""
    records = await load_records(manifests, druks_db, "guest_keys", GUEST_SHELVES + workflow)
    await add_row(druks_db, records.Shelf, {"code": "top", "patron": "call-2"})
    await add_row(druks_db, records.Shelf, {"code": "base", "patron": guest_call.user_id})
    row = await add_row(druks_db, records.Book, {"title": "Dune", "patron": guest_call.user_id})
    books = "/api/apps/guest_keys/actions/records/book"
    start = f"{books}/{row}/workflows/compare/start"

    async with call_as(guest_call.account, guest_call) as client:
        add = await client.post(f"{books}/add", json={"title": "Home", "shelf": "top"})
        edit = await client.patch(f"{books}/{row}/edit", json={"shelf": "top"})
        other = await client.post(start, json={"other": "top"})
        nested = await client.post(start, json={"other": "base", "options": {"alternative": "top"}})
        own = await client.post(start, json={"other": "base"})

    for answer in (add, edit, other, nested):
        assert answer.status_code == 422
        assert "the key 'top', and it names no row" in answer.json()["detail"]
    assert own.status_code == 202


async def test_a_guest_list_hides_the_link_and_the_owner_of_another_guest(
    manifests, declared_services, druks_db, guest_call
):
    records = await load_records(manifests, druks_db, "guest_links", GUEST_SHELVES)
    shelf = await add_row(druks_db, records.Shelf, {"code": "top", "patron": "call-2"})
    await add_row(
        druks_db,
        records.Book,
        {"title": "Home", "patron": guest_call.user_id, "_shelf_id": shelf, "shelf": shelf},
    )

    async with call_as(guest_call.account, guest_call) as client:
        page = await client.get("/api/apps/guest_links/actions/records/book")

    [book] = page.json()["rows"]
    assert (book["owner"], book["fields"]["shelf"]) == (None, None)


async def test_the_answer_to_a_guest_names_no_row_of_another_guest(
    manifests, declared_services, druks_db, guest_call
):
    workflow = """
  - name: inventory
    record: Shelf
    runs:
      onRecordChange: [Shelf.books]
    needs: [label]
    steps:
      - {name: count, run: "true"}
"""
    records = await load_records(manifests, druks_db, "guest_answers", GUEST_SHELVES + workflow)
    shelf = await add_row(druks_db, records.Shelf, {"code": "top", "patron": "call-2"})
    book = await add_row(
        druks_db,
        records.Book,
        {"title": "Home", "patron": guest_call.user_id, "_shelf_id": shelf, "shelf": shelf},
    )

    async with call_as(guest_call.account, guest_call) as client:
        removed = await client.delete(f"/api/apps/guest_answers/actions/records/book/{book}")

    assert removed.json()["not_started"] == []


async def test_the_answer_to_a_guest_names_no_run_on_a_row_of_another_guest(
    manifests, declared_services, druks_db, guest_call, monkeypatch
):
    workflow = """
  - name: inventory
    record: Shelf
    runs:
      onRecordChange: [Shelf.books]
    steps:
      - {name: count, run: "true"}
"""
    records = await load_records(manifests, druks_db, "guest_runs", GUEST_SHELVES + workflow)
    start = AsyncMock(return_value="run-1")
    monkeypatch.setattr(get_workflow("guest_runs.inventory"), "start", start)
    shelf = await add_row(druks_db, records.Shelf, {"code": "top", "patron": "call-2"})
    book = await add_row(
        druks_db,
        records.Book,
        {"title": "Home", "patron": guest_call.user_id, "_shelf_id": shelf, "shelf": shelf},
    )

    async with call_as(guest_call.account, guest_call) as client:
        removed = await client.delete(f"/api/apps/guest_runs/actions/records/book/{book}")

    assert (removed.json()["started"], removed.json()["not_started"]) == ([], [])
    # The change of the shelf starts the run, and only the answer leaves it out.
    [started] = start.await_args_list
    assert started.kwargs["subject"].id == shelf


async def test_a_guest_field_is_text_on_the_page_and_in_neither_form(
    manifests, declared_services, druks_db
):
    shelves = GUEST_SHELVES.replace("label, type: text", "label, type: text, editable: true")
    records = await load_records(manifests, druks_db, "guest_pages", shelves)
    row = await add_row(druks_db, records.Shelf, {"code": "top", "patron": "call-1"})
    pages = "/api/apps/guest_pages/pages/shelf"
    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get(pages)).json()
        detail = (await client.get(f"{pages}/{row}")).json()

    [add] = listing["controls"]
    headers, [cells] = read_table(listing, "shelf")
    form, inputs = read_row_form(detail)
    # A sender ID is not a phone number, and a page shows no internal ID.
    assert cells[headers.index("Patron")] == "A guest without a phone number"
    assert [field["name"] for field in add["fields"]] == ["code"]
    assert list(inputs) == ["label"]
    [fact] = [field for field in detail["editAside"][0]["facts"] if field["label"] == "Patron"]
    assert fact["value"]["text"] == "A guest without a phone number"


async def test_no_tool_takes_the_guest_even_in_a_list_of_rows(
    manifests, declared_services, druks_db
):
    workflow = """
  - name: review
    record: Shelf
    runs: {onDemand: true}
    inputs: [{name: drafts, type: Book, many: true}]
    steps: [{name: check, run: "true"}]
"""
    await load_records(manifests, druks_db, "guest_tools", GUEST_SHELVES + workflow)
    app = get_app("guest_tools")
    api = FastAPI()
    api.include_router(actions.get_routes(app))

    schema = api.openapi()

    for body in schema["components"]["schemas"].values():
        assert "patron" not in body.get("properties", {})
    for path in schema["paths"].values():
        for operation in path.values():
            assert all(
                parameter["name"] not in ("guest", CONVERSATION_HEADER)
                for parameter in operation.get("parameters", [])
            )


async def test_connection_summaries_show_only_the_callers_sign_ins(
    manifests, declared_services, druks_db
):
    ana, _ = await load_mailboxes(manifests, druks_db, "mail_summaries")

    summaries = await Connection.list_summaries(ana)

    assert [summary.key for summary in summaries] == ["Ana@Example.com"]


async def test_a_scoped_service_lists_only_the_given_accounts_sign_ins(
    manifests, declared_services, druks_db
):
    _, bo = await load_mailboxes(manifests, druks_db, "mail_scope")

    connections = await get_app("mail_scope").gmail.list_for_account(account=bo)

    assert [connection.login for connection in connections] == ["bo@example.com"]


async def test_a_record_whose_key_is_a_sign_in_has_each_action(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "mail_actions", MAILBOXES)

    assert list(get_app("mail_actions").operations()) == [
        "add_mailbox",
        "edit_mailbox",
        "list_mailbox",
        "remove_mailbox",
        "start_sort_mail",
    ]


async def test_an_add_keeps_the_sign_in_of_the_caller_and_shows_its_email(
    manifests, declared_services, druks_db
):
    ana, _ = await load_mailboxes(manifests, druks_db, "mail_adds")

    async with call_as(ana) as client:
        added = await client.post(
            "/api/apps/mail_adds/actions/records/mailbox/add", json={"account": "ana@EXAMPLE.com"}
        )
        again = await client.post(
            "/api/apps/mail_adds/actions/records/mailbox/add", json={"account": "ana@example.com"}
        )
        others = await client.post(
            "/api/apps/mail_adds/actions/records/mailbox/add", json={"account": "bo@example.com"}
        )

    table = sys.modules["druks_manifest_mail_adds.manifest"].Mailbox.__table__
    kept = await druks_db.scalar(select(table.c.account))
    assert (added.status_code, added.json()["key"]) == (201, "Ana@Example.com")
    assert kept == (
        await druks_db.scalar(select(VaultSecret.id).where(VaultSecret.account_id == ana.id))
    )
    [issue] = again.json()["detail"]
    assert issue["loc"] == ["body", "account"]
    assert issue["msg"] == "A Mailbox with this Account exists. Give another Account."
    assert (others.status_code, others.json()["detail"]) == (
        422,
        "You have no sign-in to gmail as 'bo@example.com'. Connect it in Settings, or give "
        "one of your sign-ins: Ana@Example.com.",
    )


async def test_only_the_person_who_signed_in_sees_and_changes_a_row_with_a_sign_in(
    manifests, declared_services, druks_db
):
    ana, bo = await load_mailboxes(manifests, druks_db, "mail_owners")
    async with call_as(ana) as client:
        added = await client.post(
            "/api/apps/mail_owners/actions/records/mailbox/add", json={"account": "ana@example.com"}
        )
    row_id = added.json()["id"]
    await druks_db.execute(update(VaultSecret).values(revoked_at=datetime.now(UTC)))

    async with call_as(bo) as client:
        board = await client.get("/api/apps/mail_owners/mailbox")
        edit = await client.patch(
            f"/api/apps/mail_owners/actions/records/mailbox/{row_id}/edit", json={"label": "x"}
        )
        start = await client.post(
            f"/api/apps/mail_owners/actions/records/mailbox/{row_id}/workflows/sort_mail/start"
        )
        remove = await client.delete(f"/api/apps/mail_owners/actions/records/mailbox/{row_id}")
    async with call_as(ana) as client:
        own_board = await client.get("/api/apps/mail_owners/mailbox")
        own_edit = await client.patch(
            f"/api/apps/mail_owners/actions/records/mailbox/{row_id}/edit", json={"label": "work"}
        )

    refused = f"Druks has no Mailbox with the id {row_id}. Give the id of a row."
    assert board.json()["rows"] == []
    assert [each.json()["detail"] for each in (edit, start, remove)] == [refused] * 3
    assert [row["summary"]["key"] for row in own_board.json()["rows"]] == ["Ana@Example.com"]
    assert own_edit.status_code == 200
    mailbox = sys.modules["druks_manifest_mail_owners.manifest"].Mailbox
    assert await mailbox.get_id_by_name(druks_db, ana, str(row_id)) == row_id
    with pytest.raises(ValidationError, match="does not name exactly one Mailbox"):
        await mailbox.get_id_by_name(druks_db, bo, str(row_id))


async def test_a_box_gets_the_token_of_the_app_that_a_service_installed(
    declared_services, druks_db
):
    class Pager(Service):
        host = "{subdomain}.pager.example"

        class Settings(BaseModel):
            subdomain: str

        class Authentication(auth.Authentication):
            oauth = auth.Oauth(
                authorization_endpoint="https://pager.example/oauth/authorize",
                token_endpoint="https://pager.example/oauth/token",
            )

    await VaultSecret.store(
        druks_db,
        Pager.secret_kind,
        Audience.service("pager"),
        identity={"subdomain": "acme"},
        secrets={},
    )
    grant = await VaultSecret.connect(
        druks_db,
        Audience.service("pager"),
        account_id=None,
        refresh_token="",
        scopes=[],
        secrets={"access_token": "token"},
    )

    step = SimpleNamespace(secrets=["pager.access_token"], access={})

    secrets = await get_box_secrets(step, {})

    assert secrets == (
        SandboxSecret(name="pager_access_token", secret_id=grant.id, host="acme.pager.example"),
    )


async def test_a_box_gets_no_token_of_a_service_with_no_installed_app(declared_services, druks_db):
    class Pager(Service):
        host = "api.pager.example"

        class Authentication(auth.Authentication):
            oauth = auth.Oauth(
                authorization_endpoint="https://pager.example/oauth/authorize",
                token_endpoint="https://pager.example/oauth/token",
            )

    step = SimpleNamespace(secrets=["pager.access_token"], access={})

    with pytest.raises(ServiceNotConnectedError, match="pager is not connected"):
        await get_box_secrets(step, {})


async def test_a_box_sends_a_sign_in_to_the_host_that_the_card_names(declared_services, druks_db):
    class Pager(Service):
        host = "{subdomain}.pager.example"

        class Settings(BaseModel):
            subdomain: str

        class Authentication(auth.Authentication):
            sign_in = auth.SignIn(
                authorization_endpoint="https://pager.example/oauth/authorize",
                token_endpoint="https://pager.example/oauth/token",
                identity_endpoint="https://pager.example/me",
                identity_key="id",
            )

    await VaultSecret.store(
        druks_db,
        Pager.secret_kind,
        Audience.service("pager"),
        identity={"subdomain": "acme"},
        secrets={},
    )
    step = SimpleNamespace(secrets=[], access={})

    secrets = await get_box_secrets(step, {"pager": "sign-in-1"})

    assert secrets == (
        SandboxSecret(name="pager", secret_id="sign-in-1", host="acme.pager.example"),
    )


async def test_a_start_keeps_the_sign_in_of_the_caller_that_an_input_names(
    manifests, declared_services, druks_db, monkeypatch
):
    ana, _ = await load_mailboxes(manifests, druks_db, "mail_starts")
    notify = """
  - name: notify
    runs:
      onDemand: true
    inputs:
      - {name: sender, type: gmail}
    steps:
      - {name: send, run: "true"}
"""
    await load_records(manifests, druks_db, "mail_starts", MAILBOXES + notify)
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("mail_starts.notify"), "start", start)
    path = "/api/apps/mail_starts/actions/workflows/notify/start"

    async with call_as(ana) as client:
        kept = await client.post(path, json={"sender": "ana@example.com"})
        refused = await client.post(path, json={"sender": "bo@example.com"})

    sign_in = await druks_db.scalar(select(VaultSecret.id).where(VaultSecret.account_id == ana.id))
    assert kept.status_code == 202
    assert started == [{"sender": sign_in}]
    assert refused.status_code == 422


async def test_the_table_of_a_record_whose_key_is_a_sign_in_matches_its_file_after_init_db(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "mail_tables", MAILBOXES)
    connection = await druks_db.connection()

    await connection.run_sync(check_file_tables)


async def add_mailbox(manifests, session, name):
    """Load ``MAILBOXES`` as the App file ``name``, add Ana's mailbox, and give Ana, Bo and
    the row."""
    ana, bo = await load_mailboxes(manifests, session, name)
    async with call_as(ana) as client:
        added = await client.post(
            f"/api/apps/{name}/actions/records/mailbox/add", json={"account": "ana@example.com"}
        )
    model = sys.modules[f"druks_manifest_{name}.manifest"].Mailbox
    return ana, bo, await session.get(model, added.json()["id"])


@pytest.mark.parametrize(
    ("caller", "can_see_anas_row", "can_see_service_row"),
    [("ana", True, False), ("bo", False, False), ("system", False, True)],
)
async def test_a_mailbox_and_its_query_agree_on_who_sees_it(
    manifests, declared_services, druks_db, caller, can_see_anas_row, can_see_service_row
):
    ana, bo, mailbox = await add_mailbox(manifests, druks_db, f"mail_visibility_{caller}")
    account = {"ana": ana, "bo": bo, "system": None}[caller]
    model = type(mailbox)
    grant = await VaultSecret.connect(
        druks_db, mailbox.sign_in.audience, account_id=None, refresh_token="", scopes=[]
    )
    service_row_id = await add_row(druks_db, model, {"account": grant.id})
    service_row = await druks_db.get(model, service_row_id)

    visible_ids = set(await druks_db.scalars(select(model.id).where(model.is_visible_to(account))))

    assert mailbox.is_visible_to(account) is can_see_anas_row
    assert (mailbox.id in visible_ids) is can_see_anas_row
    assert service_row.is_visible_to(account) is can_see_service_row
    assert (service_row_id in visible_ids) is can_see_service_row


async def test_only_the_owner_reads_the_page_of_a_row_with_a_sign_in(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_pages")

    async with call_as(ana) as client:
        own = await client.get(f"/api/apps/mail_pages/mailbox/{row.id}")
    async with call_as(bo) as client:
        page = await client.get(f"/api/apps/mail_pages/mailbox/{row.id}")

    assert own.json()["summary"]["key"] == "Ana@Example.com"
    assert (page.status_code, page.json()["detail"]) == (
        404,
        f"Druks has no mailbox '{row.id}'. Open a mailbox that the board lists.",
    )


HOME_RECORDS = (
    RECORDS.replace("name: due", "name: compared_at")
    + """
  - name: watch_product
    record: Product
    steps:
      - {name: watch, run: "true"}
"""
)


def blocks_of(page, kind):
    """Descend into both columns and stacks in page order."""
    for block in page.get("blocks", []):
        if block["block"] == kind:
            yield block
        yield from blocks_of(block, kind)


def read_table(page, record):
    """The headers of the table of ``record`` on ``page``, and each row as its cells. A
    cell is its text, number or time, and a cell that links a row is that text with the
    subject type and the id of the row."""
    table = next(section for section in blocks_of(page, "section") if section["name"] == record)[
        "blocks"
    ][0]
    rows = []
    for row in table["rows"]:
        cells = []
        for cell in row["cells"]:
            if type(cell) is list:
                cells.append([chip["text"] for chip in cell])
                continue
            shown = cell.get("text", cell.get("number", cell.get("when", cell["value"])))
            if cell.get("link"):
                subject = cell["link"]["subject"]
                shown = (shown, subject["subjectType"], subject["subjectId"])
            cells.append(shown)
        rows.append(cells)
    return [column["label"] for column in table["columns"]], rows


async def test_the_list_page_shows_each_field_of_a_row_in_its_cell(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "home_cells", HOME_RECORDS)
    product = await add_row(druks_db, records.Product, {"name": "druks"})
    peer = await add_row(
        druks_db,
        records.Peer,
        {
            "repo": "getdruks/druks",
            "title": "Druks",
            "handle": "druks",
            "stage": "new",
            "score": 12,
            "active": False,
            "compared_at": datetime(2026, 12, 7, tzinfo=UTC),
            "product": product,
            "tags": ["fast", "small"],
        },
    )
    await add_row(druks_db, records.Feature, {"title": "Pages", "_peer_id": peer})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/home_cells/pages/peer")).json()

    headers, [row] = read_table(page, "peer")
    assert list(zip(headers, row, strict=True)) == [
        ("Repo", ("getdruks/druks", "peer", str(peer))),
        ("Title", "Druks"),
        ("Handle", "druks"),
        ("Stage", "New"),
        ("Score", 12),
        ("Active", "No"),
        ("Compared at", "2026-12-07T00:00:00Z"),
        ("Product", ("druks", "product", str(product))),
        ("Tags", "fast, small"),
        ("Features", ["Pages"]),
    ]


async def test_the_columns_of_a_record_give_the_columns_of_its_list_in_their_order(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests,
        druks_db,
        "home_columns",
        HOME_RECORDS.replace(
            "  - name: Peer\n", "  - name: Peer\n    columns: [score, status, repo]\n"
        ),
    )
    peer = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "score": 1.5})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/home_columns/pages/peer")).json()

    assert read_table(page, "peer") == (
        ["Repo", "Score"],
        [[("getdruks/druks", "peer", str(peer)), 1.5]],
    )


async def test_a_row_with_no_key_shows_its_first_text_and_links_to_its_page(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests,
        druks_db,
        "home_memos",
        """
records:
  - name: Memo
    columns: [body]
    fields:
      - {name: body, type: text}
workflows:
  - name: tidy
    record: Memo
    steps:
      - {name: tidy, run: "true"}
""",
    )
    memo = await add_row(druks_db, records.Memo, {"body": "Ship it"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/home_memos/pages/memo")).json()

    assert read_table(page, "memo") == (
        ["Body"],
        [[("Ship it", "memo", str(memo))]],
    )


ADD_FORM = RECORDS.replace(
    "      - name: score\n        type: number\n",
    "      - name: score\n        type: number\n        minimum: 0\n        maximum: 10\n",
).replace(
    """  - name: compare_peer
    record: Peer
""",
    """  - name: compare_peer
    record: Peer
    runs:
      onRecordAdd: true
    inputs:
      - {name: title, optional: true, help: The name that people know.}
      - {name: profile, optional: true}
      - {name: handle, optional: true}
      - {name: stage, optional: true, default: known}
      - {name: score, optional: true}
      - {name: active, optional: true}
      - {name: due, optional: true, default: "2026-12-07T09:30:00"}
      - {name: product, optional: true}
      - {name: tags, optional: true}
      - {name: features, optional: true}
      - {name: sizes, type: number, many: true, optional: true}
      - {name: note, type: text, label: Note to the agent}
""",
)


async def test_the_add_form_of_a_record_gives_each_value_of_its_add_the_field_of_its_type(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "add_form", ADD_FORM)
    await add_row(druks_db, records.Product, {"name": "druks"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/add_form/pages/peer/add")).json()

    [form] = page["blocks"]
    fields = {field["name"]: field for field in form["fields"]}
    assert (page["title"], form["action"]["operation"]) == ("Add Peer", "add_peer")
    # The list of features holds rows, and an add makes one row.
    assert [(field["field"], field["name"]) for field in form["fields"]] == [
        ("text", "repo"),
        ("text", "title"),
        ("text_area", "profile"),
        ("text", "handle"),
        ("select", "stage"),
        ("number", "score"),
        ("checkbox", "active"),
        ("date_time", "due"),
        ("select", "product"),
        ("text_area", "tags"),
        ("text_area", "sizes"),
        ("text", "note"),
    ]
    assert fields["title"]["helpText"] == "The name that people know."
    assert [option["value"] for option in fields["stage"]["options"]] == ["new", "known"]
    assert (fields["stage"]["value"], fields["due"]["value"]) == ("known", "2026-12-07T09:30:00Z")
    assert (fields["score"]["minimum"], fields["score"]["maximum"]) == (0, 10)
    assert [option["value"] for option in fields["product"]["options"]] == ["druks"]
    assert (fields["note"]["label"], fields["note"]["isRequired"]) == ("Note to the agent", True)


async def test_a_row_sent_as_the_add_form_sends_it_shows_in_the_list(
    manifests, declared_services, druks_db, github
):
    records = await load_records(manifests, druks_db, "add_form_post", ADD_FORM)
    await add_row(druks_db, records.Product, {"name": "druks"})
    # The shell sends an empty text for each text field left empty, a time in UTC, and a
    # list field as its lines, numbers too.
    sent = {
        "repo": "acme/site",
        "title": "",
        "profile": "",
        "handle": "",
        "stage": "",
        "score": None,
        "active": True,
        "due": "2026-12-07T04:00:00.000Z",
        "product": "druks",
        "tags": ["fast", "small"],
        "sizes": ["3", "4"],
        "note": "Look at the docs.",
    }

    async with asgi_client(mount_app_files()) as client:
        added = await client.post("/api/apps/add_form_post/actions/records/peer/add", json=sent)
        page = (await client.get("/api/apps/add_form_post/pages/peer")).json()

    _, [row] = read_table(page, "peer")
    assert added.status_code == 201
    assert row[:9] == [
        ("acme/site", "peer", str(added.json()["id"])),
        "",
        "",
        "",
        "",
        "Yes",
        "2026-12-07T04:00:00Z",
        "druks",
        "fast, small",
    ]


NO_FORMS = """
records:
  - name: Ping
    fields:
      - {name: host, type: slug, key: true}
    saves:
      onEvent:
        pinger.pinged: {}
  - name: Inbox
    fields:
      - {name: account, type: gmail, key: true}
  - name: Note
    fields:
      - {name: title, type: slug, key: true}
  - name: Brief
    fields:
      - {name: topic, type: slug, key: true}
workflows:
  - name: answer_ping
    record: Ping
    steps:
      - {name: answer, run: "true"}
  - name: sort_inbox
    record: Inbox
    steps:
      - {name: sort, run: "true"}
  - name: file_note
    record: Note
    runs:
      onRecordAdd: true
    inputs:
      - {name: mailbox, type: gmail}
    steps:
      - {name: file, run: "true"}
  - name: write_brief
    record: Brief
    runs:
      onRecordAdd: true
      onDemand: true
    inputs:
      - name: sources
        fields:
          - {name: url, type: text}
    steps:
      - {name: write, run: "true"}
"""


async def test_a_record_whose_add_the_form_cannot_give_whole_has_no_add_form(
    manifests, declared_services, druks_db, pinger
):
    nested = NO_FORMS.replace(
        "          - {name: url, type: text}",
        "          - name: links\n            fields:\n              - {name: url, type: text}\n"
        "      - {name: mailbox, type: gmail}",
    )
    records = await load_records(manifests, druks_db, "no_forms", nested)
    brief = await add_row(druks_db, records.Brief, {"topic": "launch"})

    async with asgi_client(mount_app_files()) as client:
        for name in ["ping", "brief"]:
            page = (await client.get(f"/api/apps/no_forms/pages/{name}")).json()
            assert not page["controls"]
        row = (await client.get(f"/api/apps/no_forms/pages/brief/{brief}")).json()

    # The page of a row offers no start that a form cannot give, and no sign-in for it.
    assert row["blocks"][-1]["label"] == "Remove Brief"
    assert not read_links(row)


def read_links(page):
    return [(block["label"], block["url"]) for block in blocks_of(page, "link")]


def empty_add(page):
    assert not page["controls"]
    [add] = next(blocks_of(page, "empty_state"))["controls"]
    return add


async def test_the_add_form_of_a_record_whose_key_is_a_sign_in_lists_the_sign_ins_of_the_caller(
    manifests, declared_services, druks_db
):
    ana, bo = await load_mailboxes(manifests, druks_db, "mail_form")
    second = await VaultSecret.connect(
        druks_db,
        Audience.service("gmail"),
        account_id=ana.id,
        refresh_token="refresh-token",
        scopes=[],
        identity={"sub": "3", "login": "ana-g", "email": "ana.g@example.com"},
    )
    cy = await Account.get_or_create(druks_db, "cy@example.com")

    pages = []
    for account in [ana, bo, cy]:
        async with call_as(account) as client:
            pages.append((await client.get("/api/apps/mail_form/pages/mailbox")).json())
    async with call_as(ana) as client:
        added = await client.post(
            "/api/apps/mail_form/actions/records/mailbox/add", json={"account": "ana-g"}
        )

    [own, other, none] = [empty_add(page)["fields"][0] for page in pages]
    assert own["field"] == "select"
    assert [option["value"] for option in own["options"]] == ["ana-g", "Ana@Example.com"]
    assert [option["value"] for option in other["options"]] == ["bo@example.com"]
    assert none["options"] == []
    settings = pages[2]["forms"]["add_mailbox"]["inputs"]["account"]
    assert settings["service"] == "Gmail"
    assert settings["connect"] == "/api/oauth/gmail/connect?next=/mail_form"
    table = sys.modules["druks_manifest_mail_form.manifest"].Mailbox.__table__
    assert added.status_code == 201
    assert await druks_db.scalar(select(table.c.account)) == second.id


GRANTED_ACCOUNTS = """
records:
  - name: Channel
    fields:
      - {name: label, type: text, key: true}
      - {name: facebook_pages, type: facebook_pages, many: true, editable: true}
      - {name: instagram, type: instagram, many: true, editable: true}
      - {name: source, type: facebook_pages}
"""


@pytest.fixture
async def granted_accounts(declared_services, druks_db):
    service_registry.register(import_module("druks.services.facebook_pages").FacebookPages)
    service_registry.register(import_module("druks.services.instagram").Instagram)
    await install_service(
        "facebook_pages",
        identity={"accounts": {"102": "South", "101": "North"}},
        access_token="token",
    )
    await install_service(
        "instagram", identity={"accounts": {"201": "studio", "202": "garden"}}, access_token="token"
    )


async def test_the_add_dialog_offers_checkboxes_for_accounts_and_agents(
    manifests, granted_accounts, druks_db
):
    workflow = """
workflows:
  - name: review
    record: Channel
    runs: {onRecordAdd: true}
    inputs:
      - {name: instagram}
      - {name: reviewers, type: agent, many: true}
    steps:
      - {name: review, run: "true"}
"""
    await load_records(manifests, druks_db, "channel_add", GRANTED_ACCOUNTS + workflow)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/channel_add/pages/channel")).json()

    add = empty_add(page)
    _, accounts, reviewers = add["fields"]
    assert accounts["field"] == reviewers["field"] == "multi_select"
    assert [option["label"] for option in accounts["options"]] == ["garden", "studio"]


async def test_the_edit_form_offers_each_granted_account_by_name(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "channel_form", GRANTED_ACCOUNTS)
    row = await add_row(druks_db, records.Channel, {"label": "news"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/channel_form/pages/channel/{row}")).json()

    _, fields = read_row_form(page)
    pages, accounts = fields["facebook_pages"], fields["instagram"]
    assert pages["field"] == accounts["field"] == "multi_select"
    assert [(item["label"], item["value"]) for item in pages["options"]] == [
        ("North", "101"),
        ("South", "102"),
    ]
    assert [(item["label"], item["value"]) for item in accounts["options"]] == [
        ("garden", "202"),
        ("studio", "201"),
    ]
    assert not read_links(page)


async def test_the_form_asks_for_an_install_when_the_grant_ends(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "channel_install", GRANTED_ACCOUNTS)
    row = await add_row(druks_db, records.Channel, {"label": "news"})
    grant = await service_registry.get("instagram").get_grant()
    await grant.revoke()

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/channel_install/pages/channel/{row}")).json()

    _, fields = read_row_form(page)
    assert fields["instagram"]["options"] == []
    settings = page["forms"]["edit_channel"]["inputs"]["instagram"]
    assert settings["install"] and settings["service"] == "Instagram"


async def test_an_edit_refuses_a_value_that_is_no_account_and_lists_the_accounts(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "channel_edit", GRANTED_ACCOUNTS)
    row = await add_row(druks_db, records.Channel, {"label": "news"})
    path = f"/api/apps/channel_edit/actions/records/channel/{row}/edit"
    async with asgi_client(mount_app_files()) as client:
        saved = await client.patch(path, json={"facebook_pages": ["102", "101"]})
        refused = await client.patch(path, json={"facebook_pages": ["101", "West"]})

    assert saved.status_code == 200
    assert refused.status_code == 422
    assert "North (101), South (102)" in refused.json()["detail"]
    model = records.Channel
    stored = await model.read_fields(druks_db, row)
    assert stored["facebook_pages"] == ["102", "101"]


async def test_the_list_and_the_row_show_granted_account_names_and_mark_removed_accounts(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "channel_list", GRANTED_ACCOUNTS)
    row = await add_row(
        druks_db,
        records.Channel,
        {"label": "news", "facebook_pages": ["102", "103"], "source": "101"},
    )
    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/apps/channel_list/pages/channel")).json()
        page = (await client.get(f"/api/apps/channel_list/pages/channel/{row}")).json()

    _, [cells] = read_table(listing, "channel")
    assert cells[1] == "South, Account removed"
    form, fields = read_row_form(page)
    assert fields["facebook_pages"]["value"] == ["102", "103"]
    assert page["editAside"][0]["facts"][-1]["value"]["text"] == "North"


ACCOUNT_POSTS = """
records:
  - name: Campaign
    columns: [name, posts.account]
    fields:
      - {name: name, type: text, key: true, editable: true}
      - {name: posts, type: Post, many: true}
  - name: Post
    views:
      - chart: {kind: bar, categories: account, series: [likes]}
      - table: {sort: [-likes]}
    fields:
      - {name: code, type: text, key: true, editable: true}
      - {name: account, type: instagram}
      - {name: likes, type: number}
navigation: [Campaign, Post]
"""


async def add_account_posts(druks_db, records):
    """A campaign with one post of the account ``studio`` and one of an account that the
    install does not have."""
    campaign = await add_row(druks_db, records.Campaign, {"name": "spring"})
    for code, account in [("first", "201"), ("second", "203")]:
        post = {"_campaign_id": campaign, "code": code, "account": account, "likes": 4}
        await add_row(druks_db, records.Post, post)


async def test_a_path_shows_the_name_of_each_account_and_marks_a_removed_account(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "account_paths", ACCOUNT_POSTS)
    await add_account_posts(druks_db, records)

    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/apps/account_paths/pages/campaign")).json()

    _, [cells] = read_table(listing, "campaign")
    assert cells[1] == "studio and Account removed"


async def test_a_chart_shows_the_name_of_each_account_and_marks_a_removed_account(
    manifests, granted_accounts, druks_db
):
    records = await load_records(manifests, druks_db, "account_charts", ACCOUNT_POSTS)
    await add_account_posts(druks_db, records)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/account_charts/pages/post")).json()

    [chart] = page["blocks"][0]["blocks"]
    assert chart["categories"] == ["studio", "Account removed"]


async def test_a_step_saves_no_listed_row_with_a_value_that_is_no_account(
    manifests, granted_accounts, druks_db
):
    sightings = SIGHTINGS.replace("tags, type: text", "tags, type: instagram")
    records = await load_records(manifests, druks_db, "profile_sightings", sightings)
    squad = records.Squad
    squad_id = await add_row(druks_db, squad, {"name": "core"})

    with pytest.raises(
        FatalError, match="'tags' holds 'attic', which is not the ID or the name of one account"
    ):
        await squad.save_rows(
            druks_db,
            squad_id,
            squad.record.fields_by_name["sightings"],
            [{"place": "Oslo", "tags": ["202", "attic"]}],
            original=[],
            changed=Changes(),
            failure="The step 'look'",
        )


async def test_a_step_saves_the_id_of_an_account_that_it_gives_by_name(
    manifests, granted_accounts, druks_db
):
    sightings = SIGHTINGS.replace("tags, type: text", "tags, type: instagram")
    records = await load_records(manifests, druks_db, "named_sightings", sightings)
    squad = records.Squad
    squad_id = await add_row(druks_db, squad, {"name": "core"})

    await squad.save_rows(
        druks_db,
        squad_id,
        squad.record.fields_by_name["sightings"],
        [{"place": "Oslo", "tags": ["202", "Studio"]}],
        original=[],
        changed=Changes(),
        failure="The step 'look'",
    )

    sighting = (await druks_db.execute(select(records.Sighting.__table__))).mappings().one()
    assert sighting["tags"] == ["202", "201"]


async def test_a_start_takes_an_account_by_its_name_and_refuses_a_value_that_gives_none(
    manifests, granted_accounts, druks_db, monkeypatch
):
    publish = """
workflows:
  - name: publish
    runs:
      onDemand: true
    inputs:
      - {name: account, type: instagram}
    steps:
      - {name: publish, run: "true"}
"""
    await load_records(manifests, druks_db, "account_starts", GRANTED_ACCOUNTS + publish)
    start = AsyncMock(return_value="run-1")
    monkeypatch.setattr(get_workflow("account_starts.publish"), "start", start)
    path = "/api/apps/account_starts/actions/workflows/publish/start"

    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(path, json={"account": "attic"})
        taken = await client.post(path, json={"account": "Studio"})

    assert refused.status_code == 422
    assert "'account' holds 'attic', which is not the ID or the name" in refused.json()["detail"]
    assert taken.status_code == 202
    assert [call.args for call in start.await_args_list] == [({"account": "201"},)]


INPUT_SIGN_IN = """
records:
  - name: Memo
    fields:
      - {name: title, type: slug, key: true}
workflows:
  - name: file_memo
    record: Memo
    runs:
      onRecordAdd: true
    inputs:
      - {name: mailbox, type: gmail, optional: true}
    steps:
      - {name: file, run: "true"}
"""


async def test_an_input_typed_with_a_service_takes_a_select_of_sign_ins(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "input_sign_in", INPUT_SIGN_IN)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await sign_in_to_gmail(druks_db, ana, "ana@example.com")

    async with call_as(ana) as client:
        page = (await client.get("/api/apps/input_sign_in/pages/memo")).json()

    mailbox = empty_add(page)["fields"][1]
    assert (mailbox["name"], mailbox["isRequired"]) == ("mailbox", False)
    assert [option["value"] for option in mailbox["options"]] == ["ana@example.com"]
    assert (
        page["forms"]["add_memo"]["inputs"]["mailbox"]["connect"]
        == "/api/oauth/gmail/connect?next=/input_sign_in"
    )


async def test_the_page_of_a_row_links_the_sign_in_that_its_start_takes(
    manifests, declared_services, druks_db
):
    on_demand = INPUT_SIGN_IN.replace("      onRecordAdd: true\n", "      onDemand: true\n")
    records = await load_records(manifests, druks_db, "start_sign_in", on_demand)
    memo = await add_row(druks_db, records.Memo, {"title": "launch"})
    ana = await Account.get_or_create(druks_db, "ana@example.com")

    async with call_as(ana) as client:
        page = (await client.get(f"/api/apps/start_sign_in/pages/memo/{memo}")).json()

    assert not list(blocks_of(page, "callout"))
    assert not page.get("disabledStarts")
    assert read_links(page) == [("Connect Gmail", "/api/oauth/gmail/connect?next=/start_sign_in")]
    assert next(blocks_of(page, "text"))["text"] == "Mailbox: Not connected"


async def test_a_required_sign_in_explains_why_the_start_is_disabled(
    manifests, declared_services, druks_db
):
    on_demand = INPUT_SIGN_IN.replace("onRecordAdd: true", "onDemand: true").replace(
        ", optional: true", ""
    )
    records = await load_records(manifests, druks_db, "need_sign_in", on_demand)
    memo = await add_row(druks_db, records.Memo, {"title": "launch"})
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    async with call_as(ana) as client:
        page = (await client.get(f"/api/apps/need_sign_in/pages/memo/{memo}")).json()

    [notice] = blocks_of(page, "callout")
    assert notice["title"] == "Gmail is not connected"
    assert notice["controls"][0]["tone"] == "primary"
    assert page["disabledStarts"] == {"start_file_memo": "Not connected"}
    assert page["controls"][0]["tone"] != "primary"


USER_FIELD = """
records:
  - name: Ticket
    fields:
      - {name: title, type: text, key: true}
      - {name: owner, type: user, editable: true}
workflows:
  - name: assign
    record: Ticket
    runs:
      onRecordAdd: true
      onDemand: true
    inputs:
      - {name: owner, optional: true}
    steps:
      - {name: assign, run: "true"}
"""


async def test_a_form_and_a_start_take_a_user_by_username_and_refuse_one_who_cannot_use_the_app(
    manifests, declared_services, druks_db, monkeypatch
):
    records = await load_records(manifests, druks_db, "user_desk", USER_FIELD)
    admin = await Account.get_or_create(druks_db, "admin@example.com")
    await admin.set_role(Role.ADMIN)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await Account.get_or_create(druks_db, "bo@example.com")
    await Team.create(druks_db, name="Desk", member_ids=[ana.id], apps=["user_desk"])
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("user_desk.assign"), "start", start)
    tickets = "/api/apps/user_desk/actions/records/ticket"
    refusal = (
        "'owner' gives the user 'bo@example.com', who cannot use the app 'user_desk'. Ask an "
        "admin to add the account to a team that lists the app, or give another user."
    )

    async with call_as(ana) as client:
        page = (await client.get("/api/apps/user_desk/pages/ticket")).json()
        added = await client.post(f"{tickets}/add", json={"title": "Door", "owner": ana.username})
        refused = await client.post(
            f"{tickets}/add", json={"title": "Lamp", "owner": "bo@example.com"}
        )
        listed = (await client.get(tickets)).json()
        start_path = f"{tickets}/{added.json()['id']}/workflows/assign/start"
        taken = await client.post(start_path, json={"owner": "admin@example.com"})
        not_taken = await client.post(start_path, json={"owner": "bo@example.com"})

    add = empty_add(page)
    owner = add["fields"][1]
    # Bo is on no team that lists the app, and an admin can use each app.
    assert (owner["field"], owner["name"]) == ("select", "owner")
    assert [option["value"] for option in owner["options"]] == [admin.username, ana.username]
    assert added.status_code == 201
    # The column holds the account, and each read shows the username.
    assert (await druks_db.scalars(select(records.Ticket.__table__.c.owner))).all() == [ana.id]
    assert [row["fields"] for row in listed["rows"]] == [{"title": "Door", "owner": ana.username}]
    assert (refused.status_code, refused.json()["detail"]) == (422, refusal)
    assert (taken.status_code, started[-1]) == (202, {"owner": admin.username})
    assert (not_taken.status_code, not_taken.json()["detail"]) == (422, refusal)


FILE_COLUMN = """
records:
  - name: Creative
    fields:
      - {name: title, type: text, key: true}
workflows:
  - name: review
    record: Creative
    steps:
      - {name: review, run: "true"}
"""


def read_foreign_keys(sync, table):
    return {
        tuple(link["constrained_columns"]): (
            link["referred_table"],
            link["referred_columns"],
            link["options"],
        )
        for link in inspect(sync).get_foreign_keys(table)
    }


async def store_file(app, name, content_type, content=b"bytes"):
    return await File.create(
        name=name, content_type=content_type, content=content, app=app, uploaded_by=None
    )


async def test_a_file_field_holds_a_link_to_a_file_or_null_and_joins_a_record_that_has_rows(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "file_column", FILE_COLUMN)
    await add_row(druks_db, records.Creative, {"title": "Launch"})

    records = await load_records(
        manifests,
        druks_db,
        "file_column",
        FILE_COLUMN.replace("key: true}\n", "key: true}\n      - {name: asset, type: file}\n"),
    )
    poster = await store_file("file_column", "poster.png", "image/png")
    await add_row(druks_db, records.Creative, {"title": "Teaser", "asset": poster})

    connection = await druks_db.connection()
    columns = await connection.run_sync(read_columns, "file_column_creative")
    links = await connection.run_sync(read_foreign_keys, "file_column_creative")
    rows = await druks_db.execute(text("SELECT title, asset FROM file_column_creative ORDER BY id"))
    assert columns["asset"] == ("VARCHAR", True)
    assert links[("asset",)] == ("files", ["id"], {"ondelete": "RESTRICT"})
    assert rows.all() == [("Launch", None), ("Teaser", poster.id)]


FILE_FIELD = """
records:
  - name: Creative
    fields:
      - {name: title, type: text, key: true}
      - {name: asset, type: file, editable: true}
      - {name: note, type: text, editable: true}
workflows:
  - name: review
    record: Creative
    runs:
      onRecordAdd: true
    inputs:
      - {name: asset, optional: true}
    steps:
      - {name: review, run: "true"}
  - name: stamp
    record: Creative
    runs:
      onDemand: true
    inputs:
      - {name: asset, optional: true}
      - {name: proof, type: file, optional: true}
    steps:
      - {name: stamp, run: "true"}
"""


async def test_the_add_form_uploads_a_file_and_an_edit_keeps_it_unless_it_gives_another_or_null(
    manifests, declared_services, druks_db, monkeypatch
):
    await load_records(manifests, druks_db, "file_desk", FILE_FIELD)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await Team.create(druks_db, name="Desk", member_ids=[ana.id], apps=["file_desk"])
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("file_desk.review"), "start", start)
    creatives = "/api/apps/file_desk/actions/records/creative"

    def read_asset():
        return druks_db.scalar(text("SELECT asset FROM file_desk_creative"))

    async with call_as(ana) as client:
        listing = (await client.get("/api/apps/file_desk/pages/creative")).json()
        uploaded = await client.post(
            "/api/apps/file_desk/uploads", files={"file": ("launch.png", b"png", "image/png")}
        )
        file_id = uploaded.json()["id"]
        added = await client.post(f"{creatives}/add", json={"title": "Launch", "asset": file_id})
        creative = added.json()["id"]
        page = (await client.get(f"/api/apps/file_desk/pages/creative/{creative}")).json()
        await client.patch(f"{creatives}/{creative}/edit", json={"note": "Brighter."})
        kept = await read_asset()
        listed = (await client.get(creatives)).json()
        another = await client.post(
            "/api/apps/file_desk/uploads", files={"file": ("launch.mp4", b"mp4", "video/mp4")}
        )
        await client.patch(f"{creatives}/{creative}/edit", json={"asset": another.json()["id"]})
        replaced = await read_asset()
        await client.patch(f"{creatives}/{creative}/edit", json={"asset": None})

    add = empty_add(listing)
    assert add["icon"] == "plus"
    assert "page" not in listing["forms"]["add_creative"]
    form = add
    _, edit_fields = read_row_form(page)
    assert [(field["field"], field["name"]) for field in form["fields"]] == [
        ("text", "title"),
        ("upload", "asset"),
    ]
    assert added.status_code == 201
    # The input of the run holds the id of the file, as an input of a link holds a key.
    assert started == [{"title": "Launch", "asset": file_id}]
    # The upload holds the file of the row. The shell does not send it again, so an edit
    # that leaves it out keeps the file.
    assert edit_fields["asset"] == {
        "field": "upload",
        "name": "asset",
        "label": "Asset",
        "helpText": "",
        "isRequired": False,
        "value": {
            "id": file_id,
            "name": "launch.png",
            "contentType": "image/png",
            "size": 3,
            "url": f"/api/files/{file_id}",
        },
        "accept": "",
    }
    assert kept == file_id
    assert [row["fields"] for row in listed["rows"]] == [
        {
            "title": "Launch",
            "asset": {"id": file_id, "name": "launch.png", "size": 3, "content_type": "image/png"},
            "note": "Brighter.",
        }
    ]
    assert replaced == another.json()["id"]
    assert await read_asset() is None


async def test_an_add_an_edit_and_a_start_refuse_a_file_that_another_app_holds(
    manifests, declared_services, druks_db, monkeypatch
):
    records = await load_records(manifests, druks_db, "file_owner", FILE_FIELD)
    stamp = AsyncMock(return_value="run-1")
    monkeypatch.setattr(get_workflow("file_owner.review"), "start", AsyncMock())
    monkeypatch.setattr(get_workflow("file_owner.stamp"), "start", stamp)
    own = await store_file("file_owner", "own.png", "image/png")
    other = await store_file("peer_tracker", "other.png", "image/png")
    deleted = await store_file("file_owner", "deleted.png", "image/png")
    await druks_db.execute(
        update(FileRecord).where(FileRecord.id == deleted.id).values(deleted_at=datetime.now(UTC))
    )
    creative = await add_row(druks_db, records.Creative, {"title": "Launch", "asset": own})
    creatives = "/api/apps/file_owner/actions/records/creative"
    starts = f"{creatives}/{creative}/workflows"

    async with asgi_client(mount_app_files()) as client:
        added = await client.post(f"{creatives}/add", json={"title": "Teaser", "asset": other.id})
        edited = await client.patch(f"{creatives}/{creative}/edit", json={"asset": other.id})
        unknown = await client.patch(f"{creatives}/{creative}/edit", json={"asset": "no-file"})
        refused = await client.patch(f"{creatives}/{creative}/edit", json={"asset": deleted.id})
        named = await client.post(f"{starts}/stamp/start", json={"asset": other.id})
        typed = await client.post(f"{starts}/stamp/start", json={"proof": other.id})
        taken = await client.post(f"{starts}/stamp/start", json={"proof": own.id})

    assert (added.status_code, added.json()["detail"]) == (
        422,
        f"'asset' gives the file '{other.id}', and the app 'file_owner' has no such file. Give "
        "a file that a person uploaded to the app, or that a step of the app saved.",
    )
    assert [each.status_code for each in (edited, unknown, refused, named)] == [422] * 4
    assert (typed.status_code, typed.json()["detail"]) == (
        422,
        f"'proof' gives the file '{other.id}', and the app 'file_owner' has no such file. Give "
        "a file that a person uploaded to the app, or that a step of the app saved.",
    )
    assert taken.status_code == 202
    assert [started.args for started in stamp.await_args_list] == [({"proof": own.id},)]
    rows = await druks_db.execute(text("SELECT title, asset FROM file_owner_creative"))
    assert rows.all() == [("Launch", own.id)]


async def test_an_edit_with_two_wrong_values_names_the_first_field_of_the_record(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests,
        druks_db,
        "file_order",
        FILE_FIELD.replace(
            "      - {name: note,",
            "      - {name: reviewer, type: user, editable: true}\n      - {name: note,",
        ),
    )
    creative = await add_row(druks_db, records.Creative, {"title": "Launch"})

    async with asgi_client(mount_app_files()) as client:
        refused = await client.patch(
            f"/api/apps/file_order/actions/records/creative/{creative}/edit",
            json={"reviewer": "nobody@example.com", "asset": "no-file"},
        )

    assert refused.status_code == 422
    assert refused.json()["detail"].startswith("'asset' gives the file 'no-file'")


async def test_who_can_use_the_app_opens_the_file_of_a_row_and_nobody_else(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "file_gate", FILE_FIELD)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    await Team.create(druks_db, name="Desk", member_ids=[ana.id], apps=["file_gate"])
    poster = await store_file("file_gate", "poster.png", "image/png", b"png")
    await add_row(druks_db, records.Creative, {"title": "Launch", "asset": poster})

    async def open_the_file(account):
        """What ``account`` gets at the address that the cell of the file links."""
        api = mount_app_files(Account(role=Role.ADMIN))
        api.include_router(files_router)
        async with asgi_client(api) as client:
            listing = (await client.get("/api/apps/file_gate/pages/creative")).json()
        table = next(section for section in listing["blocks"] if section["name"] == "creative")
        [[_, (_, address), *_]] = read_cells(table["blocks"][0])
        api = mount_app_files(account)
        api.include_router(files_router)
        async with asgi_client(api) as client:
            return await client.get(address)

    opened = await open_the_file(ana)
    with pytest.raises(PermissionDenied) as refused:
        await open_the_file(bo)

    assert (opened.status_code, opened.content) == (200, b"png")
    assert str(refused.value) == (
        "bo@example.com cannot use the app file_gate. Ask an admin to add bo@example.com to a "
        "team that lists the app."
    )


FILE_PAGE = """
records:
  - name: Creative
    fields:
      - {name: title, type: text, key: true}
      - {name: poster, type: file}
      - {name: clip, type: file}
      - {name: brief, type: file}
      - {name: draft, type: file}
      - {name: sketch, type: file}
workflows:
  - name: review
    record: Creative
    steps:
      - {name: review, run: "true"}
"""


async def test_a_row_shows_an_image_plays_an_mp4_links_each_other_file_and_says_one_is_gone(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "file_page", FILE_PAGE)
    poster = await store_file("file_page", "poster.png", "image/png")
    clip = await store_file("file_page", "clip.mp4", "video/mp4")
    brief = await store_file("file_page", "brief.pdf", "application/pdf")
    draft = await store_file("file_page", "draft.png", "image/png")
    await druks_db.execute(
        update(FileRecord).where(FileRecord.id == draft.id).values(deleted_at=datetime.now(UTC))
    )
    creative = await add_row(
        druks_db,
        records.Creative,
        {"title": "Launch", "poster": poster, "clip": clip, "brief": brief, "draft": draft},
    )

    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/apps/file_page/pages/creative")).json()
        page = (await client.get(f"/api/apps/file_page/pages/creative/{creative}")).json()

    assert page["title"] == "Launch"
    table = next(blocks_of(listing, "table"))
    assert next(blocks_of(page, "image"))["url"] == poster.url
    assert next(blocks_of(page, "video"))["url"] == clip.url
    body, pictures = blocks_of(page, "columns")
    assert body["layout"] == "sidebar" and pictures["layout"] == "even"
    assert [part["title"] for part in pictures["blocks"]] == ["Poster", "Clip"]
    assert [(block["title"], block["files"][0]["url"]) for block in blocks_of(page, "files")] == [
        ("", poster.url),
        ("", clip.url),
        ("Brief", brief.url),
    ]
    assert next(blocks_of(page, "text"))["text"] == "The file is gone."

    assert read_cells(table)[0][1:6] == [
        ("poster.png", f"/api/files/{poster.id}"),
        ("clip.mp4", f"/api/files/{clip.id}"),
        ("brief.pdf", f"/api/files/{brief.id}"),
        "The file is gone.",
        "",
    ]


async def test_home_lists_the_only_visible_row_and_its_link_opens_the_row(
    manifests, declared_services, druks_db
):
    ana, _, row = await add_mailbox(manifests, druks_db, "mail_home")
    app = get_app("mail_home")
    [listing] = app.navigation_pages()

    async with call_as(ana) as client:
        home = (await client.get("/api/apps/mail_home/pages")).json()
        assert home["listTotal"] == 1
        subject = next(blocks_of(home, "table"))["rows"][0]["cells"][0]["link"]["subject"]
        path = f"/{subject['subjectType']}/{subject['subjectId']}"
        assert path == f"/mailbox/{row.id}"
        page = (await client.get(f"/api/apps/mail_home/pages{path}")).json()
        [parent] = page["parents"]
        assert (parent["page"], parent["label"]) == (listing.name, "Mailboxes")
        own = (await client.get(f"/api/apps/mail_home/pages{listing.route}")).json()

    assert [control["label"] for control in own["controls"]] == ["Add Mailbox"]
    assert read_table(own, "mailbox") == (
        ["Account", "Label"],
        [[("Ana@Example.com", "mailbox", str(row.id)), ""]],
    )


async def test_home_shows_the_empty_list_and_add_when_all_rows_belong_to_someone_else(
    manifests, declared_services, druks_db
):
    _, bo, _ = await add_mailbox(manifests, druks_db, "mail_empty")

    async with call_as(bo) as client:
        page = (await client.get("/api/apps/mail_empty/pages")).json()

    assert page["title"] == "Mailboxes"
    add = empty_add(page)
    assert add["label"] == "Add Mailbox"
    assert next(blocks_of(page, "empty_state"))["title"] == "No Mailboxes yet"
    assert not list(blocks_of(page, "table"))


async def test_home_lists_the_callers_rows_even_when_they_have_one(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_counts")
    await sign_in_to_gmail(druks_db, bo, "work@example.com", sub="3")

    async with call_as(bo) as client:
        for account in ["bo@example.com", "work@example.com"]:
            await client.post(
                "/api/apps/mail_counts/actions/records/mailbox/add", json={"account": account}
            )
        page = (await client.get("/api/apps/mail_counts/pages")).json()
    async with call_as(ana) as client:
        own = (await client.get("/api/apps/mail_counts/pages")).json()

    _, rows = read_table(page, "mailbox")
    assert [cells[0][0] for cells in rows] == ["work@example.com", "bo@example.com"]
    assert next(blocks_of(own, "table"))["rows"][0]["cells"][0]["link"]["subject"] == {
        "subjectApp": "mail_counts",
        "subjectType": "mailbox",
        "subjectId": str(row.id),
    }


async def test_only_the_owner_reads_and_acts_on_a_run_on_a_row_with_a_sign_in(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_runs")
    run = await seed_run(druks_db, kind="mail_runs.sort_mail", subject=row, account_id=ana.id)
    call = await seed_call(druks_db, run, "sort")
    artifact = Artifact(agent_call_id=call.id, kind="markdown", title="Plan", path="plan.md")
    druks_db.add(artifact)
    notification = await Notification.create(
        druks_db, account_id=bo.id, reason="asked", body="b", run_id=run.id
    )
    await druks_db.flush()
    reads = [
        ("get", f"/api/runs/{run.id}"),
        ("post", f"/api/runs/{run.id}/resume"),
        ("post", f"/api/runs/{run.id}/cancel"),
        ("post", f"/api/runs/{run.id}/retry"),
        ("get", f"/api/runs/{run.id}/secrets"),
        ("get", f"/api/gates/{run.id}"),
        ("post", f"/api/gates/{run.id}/answer"),
        ("get", f"/api/agent-calls/{call.id}"),
        ("get", f"/api/artifacts/{artifact.id}"),
        ("get", f"/api/notifications/{notification.id}"),
    ]

    async def read(account, requests):
        # "hidden" is the answer for an object that does not exist: the web app gives a 404.
        api = mount_app_files(account)
        for router in (runs.router, artifacts.router, gateway.router, notification_routes.router):
            api.include_router(router)
        answers = []
        token = current_account_id.set(account.id)
        try:
            async with asgi_client(api) as client:
                for method, path in requests:
                    try:
                        answers.append((await client.request(method, path, json={})).status_code)
                    except ObjectNotFound:
                        answers.append("hidden")
        finally:
            current_account_id.reset(token)
        return answers

    hidden = await read(bo, reads)
    own = await read(ana, reads[:1])

    assert hidden == ["hidden"] * len(reads)
    assert own == [200]


async def test_only_the_owner_answers_a_run_on_a_row_with_a_sign_in(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_answers")
    run = await seed_run(
        druks_db,
        kind="mail_answers.sort_mail",
        subject=row,
        state="parked",
        input_gate="review",
        input_request={"approver": bo.username},
        account_id=ana.id,
    )

    with pytest.raises(AnswerNotAllowedError) as refused:
        await validate_in_app_answer(
            druks_db, run, account_id=bo.id, control="approve", answers={}, edits={}, note=""
        )
    with pytest.raises(AnswerNotAllowedError) as nobody:
        await validate_in_app_answer(
            druks_db, run, account_id=None, control="approve", answers={}, edits={}, note=""
        )

    owner_only = "Only the person who owns Ana@Example.com can answer this run."
    assert str(refused.value) == str(nobody.value) == owner_only


async def test_only_the_owner_finds_the_runs_of_a_row_with_a_sign_in_in_a_list(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_lists")
    going = await seed_run(druks_db, kind="mail_lists.sort_mail", subject=row, account_id=ana.id)
    await seed_run(
        druks_db,
        kind="mail_lists.sort_mail",
        state="parked",
        input_gate="review",
        input_request={"approver": bo.username, "presentation": "in_app"},
        account_id=ana.id,
    )

    async def list_open(account):
        api = mount_app_files(account)
        api.include_router(subjects.router)
        async with asgi_client(api) as client:
            answer = await client.get("/api/open-subjects")
        return [
            workflow["run"]
            for subject in answer.json()["subjects"]
            for workflow in subject["workflows"]
        ]

    waiting = select(Run.id).where(Run.needs_answer_from(bo, await Catalog.current(druks_db)))

    agent = Agent(
        name="Mail sorter",
        slug="mail-sorter",
        description="Sorts mail",
        instructions="Sort.",
        skills=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        owner_id=ana.id,
        is_private=False,
    )
    druks_db.add(agent)
    await druks_db.flush()
    chat = await Conversation.create(druks_db, account_id=ana.id, body="Sort", agent_id=agent.id)
    going.conversation_id = chat.id
    await druks_db.flush()

    async def list_agent_runs(account):
        runs = await Run.list_for_agent(
            druks_db, agent.id, account=account, workflows=[get_workflow("mail_lists.sort_mail")]
        )
        return [run.id for run in runs]

    assert (await list_open(ana), await list_open(bo)) == ([going.id], [])
    assert (await list_agent_runs(ana), await list_agent_runs(bo)) == ([going.id], [])
    assert list(await druks_db.scalars(waiting)) == []


async def test_only_the_owner_finds_the_activity_of_a_row_with_a_sign_in(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_feed")
    await Event.announce(druks_db, row, "mailbox.sorted", {"summary": "sorted"})
    app = get_app("mail_feed")

    async def list_topics(account):
        catalog = await Catalog.current(druks_db)
        history = Event.get_history(apps=[app], account=account, catalog=catalog)
        return list(await druks_db.scalars(history.with_only_columns(Event.type)))

    assert await list_topics(ana) == ["mailbox.sorted"]
    assert await list_topics(bo) == []


async def test_a_list_gives_the_newest_rows_part_by_part_with_their_links_and_no_long_text(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "list_pages")
    product = await add_row(druks_db, records.Product, {"name": "druks"})
    first = await add_row(
        druks_db,
        records.Peer,
        {"repo": "acme/one", "profile": "# One", "score": 12, "product": product, "tags": ["ai"]},
    )
    second = await add_row(druks_db, records.Peer, {"repo": "acme/two"})
    third = await add_row(druks_db, records.Peer, {"repo": "acme/three"})

    async with asgi_client(mount_app_files()) as client:
        page = await client.get("/api/apps/list_pages/actions/records/peer", params={"limit": 2})
        rest = await client.get(
            "/api/apps/list_pages/actions/records/peer",
            params={"limit": 2, "before": page.json()["next_cursor"]},
        )

    assert [row["id"] for row in page.json()["rows"]] == [third, second]
    assert page.json()["next_cursor"] == second
    [row] = rest.json()["rows"]
    assert (row["id"], rest.json()["next_cursor"]) == (first, None)
    assert row["fields"]["product"] == {"id": product, "key": "druks"}
    assert "profile" not in row["fields"]


async def test_a_many_field_that_the_add_leaves_out_lists_and_reads_as_an_empty_list(
    manifests, declared_services, druks_db
):
    # The add writes each input of its body, so it writes None for 'tags'.
    tagging = (
        "workflows:\n  - name: tag_squad\n    record: Squad\n    runs:\n"
        "      onRecordAdd: true\n    inputs:\n      - {name: tags, optional: true}\n"
        '    steps:\n      - {name: tag, run: "true"}\n'
    )
    records = await load_records(manifests, druks_db, "unfilled_tags", SQUADS + tagging)

    async with asgi_client(mount_app_files()) as client:
        added = await client.post(
            "/api/apps/unfilled_tags/actions/records/squad/add", json={"name": "core"}
        )
        page = await client.get("/api/apps/unfilled_tags/actions/records/squad")

    [row] = page.json()["rows"]
    assert row["fields"]["tags"] == []
    squad = records.Squad
    values = await squad.read_fields(druks_db, added.json()["id"])
    template = get_template_from_text("{{ record.tags }}", is_typed=True)
    assert await template.render_async(record=values) == []


TWO_LINKS = """
records:
  - name: Person
    fields:
      - {name: login, type: slug, key: true}
  - name: Ticket
    fields:
      - {name: title, type: text, key: true}
      - {name: reporter, type: Person}
      - {name: assignee, type: Person}
"""


async def test_a_list_gives_the_key_of_each_of_two_links_to_one_record(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "two_links", TWO_LINKS)
    ana = await add_row(druks_db, records.Person, {"login": "ana"})
    bo = await add_row(druks_db, records.Person, {"login": "bo"})
    await add_row(druks_db, records.Ticket, {"title": "Fix", "reporter": ana, "assignee": bo})

    async with asgi_client(mount_app_files()) as client:
        page = await client.get("/api/apps/two_links/actions/records/ticket")

    [row] = page.json()["rows"]
    assert (row["fields"]["reporter"], row["fields"]["assignee"]) == (
        {"id": ana, "key": "ana"},
        {"id": bo, "key": "bo"},
    )


async def test_a_list_gives_the_rows_of_a_key_or_whose_key_holds_a_text(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "list_keys")
    druks = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "profile": "# Druks"})
    drukbox = await add_row(druks_db, records.Peer, {"repo": "getdruks/drukbox"})
    await add_row(druks_db, records.Peer, {"repo": "acme/site"})
    url = "/api/apps/list_keys/actions/records/peer"

    async with asgi_client(mount_app_files()) as client:
        keyed = await client.get(url, params={"key": "getdruks/druks"})
        searched = await client.get(url, params={"search": "DRUKS"})
        unknown = await client.get(url, params={"key": "acme/none"})
        percent = await client.get(url, params={"search": "%"})
        refused = [await client.get(url, params={"limit": limit}) for limit in (0, 201)]

    assert [(row["id"], row["fields"]["profile"]) for row in keyed.json()["rows"]] == [
        (druks, "# Druks")
    ]
    assert [row["id"] for row in searched.json()["rows"]] == [drukbox, druks]
    assert "profile" not in searched.json()["rows"][0]["fields"]
    assert unknown.json() == {"rows": [], "next_cursor": None}
    assert percent.json()["rows"] == []
    assert [response.status_code for response in refused] == [422, 422]


async def test_a_list_gives_each_listed_row_of_a_key_with_the_row_that_lists_it(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "list_owners")
    peer = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    product = await add_row(druks_db, records.Product, {"name": "druks"})
    by_peer = await add_row(druks_db, records.Feature, {"_peer_id": peer, "title": "Sandboxes"})
    by_product = await add_row(
        druks_db, records.Feature, {"_product_id": product, "title": "Sandboxes"}
    )

    async with asgi_client(mount_app_files()) as client:
        listed = await client.get(
            "/api/apps/list_owners/actions/records/feature", params={"key": "Sandboxes"}
        )

    assert listed.json()["rows"] == [
        {
            "id": by_product,
            "key": "Sandboxes",
            "owner": {"record": "Product", "id": product, "key": "druks"},
            "fields": {"title": "Sandboxes"},
        },
        {
            "id": by_peer,
            "key": "Sandboxes",
            "owner": {"record": "Peer", "id": peer, "key": "getdruks/druks"},
            "fields": {"title": "Sandboxes"},
        },
    ]


LIST_SHAPES = """
records:
  - name: Score
    fields:
      - {name: points, type: number, key: true}
  - name: Memo
    fields:
      - {name: body, type: text}
  - name: Mark
    fields:
      - {name: body, type: text}
workflows:
  - name: read_memo
    record: Memo
    steps:
      - {name: read, run: "true"}
"""


async def test_a_list_reads_a_number_key_and_gives_no_key_to_a_record_with_no_key_field(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "list_shapes", LIST_SHAPES)
    whole = await add_row(druks_db, records.Score, {"points": 12})
    half = await add_row(druks_db, records.Score, {"points": 1.5})
    memo = await add_row(druks_db, records.Memo, {"body": "a"})
    mark = await add_row(druks_db, records.Mark, {"body": "b"})
    url = "/api/apps/list_shapes/actions/records"

    async with asgi_client(mount_app_files()) as client:
        by_whole = await client.get(f"{url}/score", params={"key": 12})
        by_half = await client.get(f"{url}/score", params={"key": 1.5})
        searched = await client.get(f"{url}/score", params={"search": "1."})
        memos = await client.get(f"{url}/memo")
        marks = await client.get(f"{url}/mark")
        refused = [
            await client.get(f"{url}/{name}", params=params)
            for name in ("memo", "mark")
            for params in ({"key": "a"}, {"search": "a"})
        ]

    assert [(row["id"], row["key"]) for row in by_whole.json()["rows"]] == [(whole, "12")]
    assert [(row["id"], row["key"]) for row in by_half.json()["rows"]] == [(half, "1.5")]
    assert [row["id"] for row in searched.json()["rows"]] == [half]
    assert memos.json()["rows"] == [
        {"id": memo, "key": None, "owner": None, "fields": {"body": "a"}}
    ]
    assert marks.json()["rows"] == [
        {"id": mark, "key": None, "owner": None, "fields": {"body": "b"}}
    ]
    assert [response.status_code for response in refused] == [422] * 4


async def test_a_list_of_rows_with_a_sign_in_gives_only_the_rows_of_the_caller_by_login(
    manifests, declared_services, druks_db
):
    ana, bo = await load_mailboxes(manifests, druks_db, "list_mail")
    url = "/api/apps/list_mail/actions/records/mailbox"
    async with call_as(ana) as client:
        added = await client.post(f"{url}/add", json={"account": "ana@example.com"})
    async with call_as(bo) as client:
        await client.post(f"{url}/add", json={"account": "bo@example.com"})
        refused = await client.get(url, params={"key": "bo@example.com"})
    async with call_as(ana) as client:
        listed = await client.get(url)

    sign_in = await druks_db.scalar(select(VaultSecret.id).where(VaultSecret.account_id == ana.id))
    assert listed.json() == {
        "rows": [
            {
                "id": added.json()["id"],
                "key": "Ana@Example.com",
                "owner": None,
                "fields": {"account": "Ana@Example.com", "label": None},
            }
        ],
        "next_cursor": None,
    }
    assert sign_in not in listed.text
    assert refused.status_code == 422


async def test_a_record_without_a_page_lists_only_the_callers_sign_ins(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "mail_list_only")
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    ana_sign_in = await sign_in_to_gmail(druks_db, ana, ana.username)
    bo_sign_in = await sign_in_to_gmail(druks_db, bo, bo.username, sub="2")
    await add_row(druks_db, records.Inbox, {"account": ana_sign_in})
    await add_row(druks_db, records.Inbox, {"account": bo_sign_in})

    async with call_as(ana) as client:
        response = await client.get("/api/apps/mail_list_only/actions/records/inbox")

    assert [row["key"] for row in response.json()["rows"]] == [ana.username]


async def test_an_edit_writes_only_the_fields_that_it_gives_and_moves_updated_at(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "edit_given", SHELVES)
    table = records.Book.__table__

    async with asgi_client(mount_app_files()) as client:
        shelf = await client.post(
            "/api/apps/edit_given/actions/records/shelf/add", json={"code": "a1"}
        )
        book = await client.post(
            "/api/apps/edit_given/actions/records/book/add", json={"title": "Dune", "shelf": "a1"}
        )
        # Druks keeps whole seconds, so the row takes an older time first.
        await druks_db.execute(update(table).values(updated_at=datetime(2026, 1, 1, tzinfo=UTC)))
        edited = await client.patch(
            f"/api/apps/edit_given/actions/records/book/{book.json()['id']}/edit",
            json={"stage": "read"},
        )

    row = (
        await druks_db.execute(
            select(table.c.title, table.c.stage, table.c.shelf, table.c.updated_at)
        )
    ).one()
    assert edited.json() == {
        "id": book.json()["id"],
        "message": "**Dune** saved.",
        "started": [],
        "not_started": [],
    }
    assert tuple(row[:3]) == ("Dune", "read", shelf.json()["id"])
    assert row.updated_at > datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(("record", "key"), [("Book", "Dune"), ("Loan", "ana")])
async def test_only_a_change_of_the_named_field_starts_the_workflow(
    manifests, declared_services, druks_db, monkeypatch, record, key
):
    app = f"watch_{record.lower()}"
    workflow = f"""
  - name: notify
    record: {record}
    runs:
      onRecordChange: [Book.stage]
    steps:
      - {{name: tell, run: "true"}}
"""
    records = await load_records(manifests, druks_db, app, SHELVES + workflow)
    await add_row(druks_db, records.Shelf, {"code": "a1"})
    book = await add_row(druks_db, records.Book, {"title": "Dune", "stage": "new"})
    await add_row(druks_db, records.Loan, {"reader": "ana", "book": book})
    notify = AsyncMock(return_value="run-1")
    monkeypatch.setattr(get_workflow(f"{app}.notify"), "start", notify)
    edit = f"/api/apps/{app}/actions/records/book/{book}/edit"

    async with asgi_client(mount_app_files()) as client:
        moved = await client.patch(edit, json={"stage": "new", "shelf": "a1"})
        read = await client.patch(edit, json={"stage": "read"})

    assert moved.json()["started"] == []
    assert read.json()["started"] == [{"workflow": "notify", "run": "run-1"}]
    assert str(notify.await_args.kwargs["subject"]) == key


async def test_a_list_starts_the_workflow_when_a_row_joins_or_leaves(
    manifests, declared_services, druks_db
):
    workflow = """
  - name: inventory
    record: Shelf
    runs:
      onRecordChange: [Shelf.books]
    steps:
      - {name: count, run: "true"}
"""
    records = await load_records(manifests, druks_db, "watch_books", SHELVES + workflow)
    await add_row(druks_db, records.Shelf, {"code": "a1"})
    books = "/api/apps/watch_books/actions/records/book"

    async with asgi_client(mount_app_files()) as client:
        added = await client.post(f"{books}/add", json={"title": "Dune", "shelf": "a1"})
        book = f"{books}/{added.json()['id']}"
        edited = await client.patch(f"{book}/edit", json={"stage": "read"})
        removed = await client.delete(book)

    for answer in (added, removed):
        assert [run["workflow"] for run in answer.json()["started"]] == ["inventory"]
    assert edited.json()["started"] == []


async def test_an_edit_moves_a_row_to_the_list_that_its_link_names_and_null_empties_the_link(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "edit_links", SHELVES)
    table = records.Book.__table__

    async with asgi_client(mount_app_files()) as client:
        await client.post("/api/apps/edit_links/actions/records/shelf/add", json={"code": "a1"})
        other = await client.post(
            "/api/apps/edit_links/actions/records/shelf/add", json={"code": "b2"}
        )
        book = await client.post(
            "/api/apps/edit_links/actions/records/book/add", json={"title": "Dune", "shelf": "a1"}
        )
        edit = f"/api/apps/edit_links/actions/records/book/{book.json()['id']}/edit"
        await client.patch(edit, json={"shelf": "b2"})
        moved = (await druks_db.execute(select(table.c.shelf, table.c["_shelf_id"]))).one()
        await client.patch(edit, json={"shelf": None})

    emptied = (await druks_db.execute(select(table.c.shelf, table.c["_shelf_id"]))).one()
    assert tuple(moved) == (other.json()["id"], other.json()["id"])
    assert tuple(emptied) == (None, None)


async def test_an_edit_that_moves_a_row_to_a_list_that_has_its_key_is_refused(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "edit_taken", SHELVES)
    table = records.Book.__table__

    async with asgi_client(mount_app_files()) as client:
        for code in ["a1", "b2"]:
            await client.post("/api/apps/edit_taken/actions/records/shelf/add", json={"code": code})
            book = await client.post(
                "/api/apps/edit_taken/actions/records/book/add",
                json={"title": "Dune", "shelf": code},
            )
        refused = await client.patch(
            f"/api/apps/edit_taken/actions/records/book/{book.json()['id']}/edit",
            json={"shelf": "a1"},
        )

    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "The list that the edit moves the Book to has a Book with the key 'Dune'. Link "
        "another row, or give another key."
    )
    assert await druks_db.scalar(select(table.c.shelf).where(table.c.id == book.json()["id"]))


async def test_the_body_of_an_add_has_the_help_of_a_field_and_the_body_of_an_edit_has_none(
    manifests, declared_services, druks_db
):
    helped = """
records:
  - name: Host
    fields:
      - {name: name, type: text, key: true, editable: true, help: The name in DNS.}
workflows:
  - name: inspect_host
    record: Host
    steps:
      - {name: inspect, run: "true"}
"""
    await load_records(manifests, druks_db, "helped_hosts", helped)

    schemas = mount_app_files().openapi()["components"]["schemas"]

    assert schemas["add_host"]["properties"]["name"]["description"] == "The name in DNS."
    assert "description" not in schemas["edit_host"]["properties"]["name"]


async def test_an_edit_refuses_a_field_that_is_not_editable(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "edit_refused", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        book = await client.post(
            "/api/apps/edit_refused/actions/records/book/add", json={"title": "Dune"}
        )
        refused = await client.patch(
            f"/api/apps/edit_refused/actions/records/book/{book.json()['id']}/edit",
            json={"title": "Emma"},
        )

    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"] == ["body", "title"]
    assert (await druks_db.scalars(select(records.Book.__table__.c.title))).all() == ["Dune"]


async def test_an_edit_a_remove_and_a_start_refuse_an_id_that_names_no_row(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "unknown_row", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        edited = await client.patch(
            "/api/apps/unknown_row/actions/records/book/7/edit", json={"stage": "read"}
        )
        removed = await client.delete("/api/apps/unknown_row/actions/records/book/7")
        started = await client.post(
            "/api/apps/unknown_row/actions/records/book/7/workflows/read_book/start"
        )

    assert (
        edited.json()["detail"]
        == removed.json()["detail"]
        == started.json()["detail"]
        == ("Druks has no Book with the id 7. Give the id of a row.")
    )


async def test_a_person_names_a_row_by_its_title_its_key_or_its_id(
    manifests, declared_services, druks_db
):
    orders = """
records:
  - name: Order
    fields:
      - {name: number, type: text, key: true}
      - {name: customer, title: true, editable: true}
"""
    order = (await load_records(manifests, druks_db, "named_orders", orders)).Order
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    acme = await add_row(druks_db, order, {"number": "A-1", "customer": "Acme Inc"})
    # The number of this order is the id of the first one.
    untitled = await add_row(druks_db, order, {"number": str(acme), "customer": ""})
    await add_row(druks_db, order, {"number": "B-1", "customer": "Globex"})
    await add_row(druks_db, order, {"number": "B-2", "customer": "Globex"})

    names = ["acme inc", "a-1", str(acme), str(untitled)]
    found = [await order.get_id_by_name(druks_db, ana, name) for name in names]

    assert found == [acme, acme, untitled, untitled]
    with pytest.raises(ValidationError, match="'globex' does not name exactly one Order"):
        await order.get_id_by_name(druks_db, ana, "globex")


async def test_a_start_reads_each_need_through_a_link_or_a_list(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "start_links", SHELVES)
    shelves = records.Shelf.__table__

    async with asgi_client(mount_app_files()) as client:
        top = await client.post(
            "/api/apps/start_links/actions/records/shelf/add", json={"code": "a1"}
        )
        bare = await client.post(
            "/api/apps/start_links/actions/records/shelf/add", json={"code": "b2"}
        )
        await druks_db.execute(update(shelves).where(shelves.c.code == "a1").values(label="Top"))
        book = await client.post(
            "/api/apps/start_links/actions/records/book/add", json={"title": "Dune", "shelf": "a1"}
        )
        row = f"/api/apps/start_links/actions/records/book/{book.json()['id']}"
        start = f"{row}/workflows/read_book/start"
        through_the_row = await client.post(start)
        through_the_call = await client.post(start, json={"shelf": "b2"})
        unknown = await client.post(start, json={"shelf": "zz"})
        listed = await client.post(
            f"/api/apps/start_links/actions/records/shelf/{top.json()['id']}/workflows/sort_shelf/start"
        )
        unlisted = await client.post(
            f"/api/apps/start_links/actions/records/shelf/{bare.json()['id']}/workflows/sort_shelf/start"
        )

    # The shelf of the row has a label, and the shelf that the call gives has none.
    assert through_the_row.status_code == listed.status_code == 202
    assert through_the_call.json()["detail"] == ("“Read book” needs the Label of the Shelf.")
    assert unknown.json()["detail"] == (
        "'shelf' gives the key 'zz', and it names no row of 'Shelf'. Give the key of one row."
    )
    assert unlisted.json()["detail"] == ("“Sort shelf” needs the Books of the Shelf.")


async def test_a_start_of_a_workflow_with_no_record_reads_each_need_in_the_call(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "start_alone", SHELVES)

    async with asgi_client(mount_app_files()) as client:
        refused = await client.post("/api/apps/start_alone/actions/workflows/count_shelves/start")
        started = await client.post(
            "/api/apps/start_alone/actions/workflows/count_shelves/start", json={"floor": "two"}
        )

    assert refused.json()["detail"] == ("“Count shelves” needs the Floor.")
    assert started.status_code == 202


async def test_a_need_that_is_false_is_empty_and_the_number_0_is_not(
    manifests, declared_services, druks_db
):
    opening = """
  - name: open_shelves
    runs:
      onDemand: true
    needs: [is_open, count]
    inputs:
      - {name: is_open, type: boolean, optional: true}
      - {name: count, type: number, optional: true}
    steps:
      - {name: open, run: "true"}
"""
    await load_records(manifests, druks_db, "start_false", SHELVES + opening)

    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(
            "/api/apps/start_false/actions/workflows/open_shelves/start",
            json={"is_open": False, "count": 0},
        )

    assert refused.json()["detail"] == ("“Open shelves” needs the Is open.")


async def test_a_start_that_leaves_out_a_required_input_with_a_default_takes_the_default(
    manifests, declared_services, druks_db, monkeypatch
):
    stock = """
  - name: stock_shelves
    runs:
      onDemand: true
    inputs:
      - {name: floor, type: text, default: ground}
      - {name: count, type: number, default: 0}
    steps:
      - {name: stock, run: "true"}
"""
    await load_records(manifests, druks_db, "start_defaults", SHELVES + stock)
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("start_defaults.stock_shelves"), "start", start)

    async with asgi_client(mount_app_files()) as client:
        answer = await client.post("/api/apps/start_defaults/actions/workflows/stock_shelves/start")

    assert answer.status_code == 202
    assert started == [{"floor": "ground", "count": 0}]


async def test_a_remove_deletes_the_row_and_the_rows_it_lists_and_empties_a_link_to_them(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "remove_rows", SHELVES)
    books = records.Book.__table__
    loans = records.Loan.__table__

    async with asgi_client(mount_app_files()) as client:
        shelf = await client.post(
            "/api/apps/remove_rows/actions/records/shelf/add", json={"code": "a1"}
        )
        book = await client.post(
            "/api/apps/remove_rows/actions/records/book/add", json={"title": "Dune", "shelf": "a1"}
        )
        await druks_db.execute(insert(loans).values(reader="ana", book=book.json()["id"]))
        removed = await client.delete(
            f"/api/apps/remove_rows/actions/records/shelf/{shelf.json()['id']}"
        )

    assert removed.status_code == 200
    assert removed.json()["message"] == "**a1** removed."
    assert not (await druks_db.scalars(select(records.Shelf.__table__.c.id))).all()
    assert not (await druks_db.scalars(select(books.c.id))).all()
    assert (await druks_db.execute(select(loans.c.reader, loans.c.book))).all() == [("ana", None)]


SAVED_PINGS = """
records:
  - name: Host
    fields:
      - {name: name, type: slug, key: true}
  - name: Ping
    fields:
      - {name: host, type: slug, key: true}
    saves:
      onEvent:
        pinger.pinged: {}
  - name: Memo
    fields:
      - {name: text, type: text, key: true}
workflows:
  - name: watch_host
    record: Host
    steps:
      - {name: watch, run: "true"}
  - name: answer_ping
    record: Ping
    steps:
      - {name: answer, run: "true"}
"""


SITES = """
records:
  - name: Site
    fields:
      - {name: repo, type: repository, key: true, editable: true}
      - {name: notes, type: markdown, editable: true}
workflows:
  - name: read_site
    record: Site
    runs:
      onRecordAdd: true
      onDemand: true
    inputs:
      - {name: repo, optional: true}
    steps:
      - {name: read, run: "true"}
  - name: compare_repos
    runs:
      onDemand: true
    inputs:
      - {name: repos, type: repository, many: true}
    steps:
      - {name: compare, run: "true"}
"""


def answer_repository(repo: str, status_code: int):
    """GitHub's answer to the read of ``repo`` with ``status_code``, as githubkit raises
    it."""
    request = httpx.Request("GET", f"https://api.github.com/repos/{repo}")
    return RequestFailed(Response(httpx.Response(status_code, request=request), Any))


@pytest.fixture
def github(monkeypatch):
    """GitHub with the App ``acme-druks``, which covers ``acme/site``. ``acme/secret`` is
    private, GitHub answers ``acme/down`` with a 503, and each other repository is
    public. GitHub names a repository in lower case. Give each repository that Druks
    read, in turn."""
    read = []

    async def get_client(repo):
        read.append(repo)
        if repo.lower() != "acme/site":
            raise GitHubAppNotInstalledError(repo, app="acme-druks")

        async def get_repository(repo):
            return {"full_name": repo.lower()}

        return SimpleNamespace(get_repository=get_repository)

    async def get_public_repository(repo):
        if repo == "acme/secret":
            raise answer_repository(repo, 404)
        if repo == "acme/down":
            raise answer_repository(repo, 503)
        return {"full_name": repo.lower()}

    monkeypatch.setattr(Github, "get_client", get_client)
    monkeypatch.setattr("druks.services.github.client.get_public_repository", get_public_repository)
    return read


async def test_an_add_keeps_a_repository_as_github_names_it_and_one_repository_is_one_key(
    manifests, declared_services, druks_db, github
):
    records = await load_records(manifests, druks_db, "add_repos", SITES)
    sites = records.Site.__table__

    async with asgi_client(mount_app_files()) as client:
        covered = await client.post(
            "/api/apps/add_repos/actions/records/site/add", json={"repo": "acme/site"}
        )
        public = await client.post(
            "/api/apps/add_repos/actions/records/site/add", json={"repo": "PyThOn/CPython"}
        )
        again = await client.post(
            "/api/apps/add_repos/actions/records/site/add", json={"repo": "ACME/Site"}
        )

    rows = (await druks_db.execute(select(sites.c.repo).order_by(sites.c.id))).scalars().all()
    assert (covered.status_code, public.status_code) == (201, 201)
    assert [each["workflow"] for each in covered.json()["started"]] == ["read_site"]
    assert rows == ["acme/site", "python/cpython"]
    [issue] = again.json()["detail"]
    assert issue["loc"] == ["body", "repo"]
    assert issue["msg"] == "A Site with this Repo exists. Give another Repo."


async def test_an_add_of_a_repository_that_github_does_not_find_or_does_not_answer_adds_no_row(
    manifests, declared_services, druks_db, github
):
    records = await load_records(manifests, druks_db, "add_unread_repos", SITES)
    sites = records.Site.__table__

    async with asgi_client(mount_app_files()) as client:
        secret = await client.post(
            "/api/apps/add_unread_repos/actions/records/site/add", json={"repo": "acme/secret"}
        )
        down = await client.post(
            "/api/apps/add_unread_repos/actions/records/site/add", json={"repo": "acme/down"}
        )

    assert (secret.status_code, down.status_code) == (422, 502)
    assert secret.json()["detail"] == (
        "Druks cannot read the repository 'acme/secret'. It does not exist, or it is private "
        "and the GitHub App acme-druks is not installed on it. Check the name, or install the "
        "App on the repository, and try again."
    )
    assert down.json()["detail"] == (
        "GitHub answered the read of the repository 'acme/down' with the status 503. Try "
        "again later."
    )
    assert (await druks_db.execute(select(sites.c.repo))).all() == []


async def test_with_no_github_app_druks_reads_a_repository_with_no_token(
    manifests, declared_services, druks_db, monkeypatch
):
    async def get_public_repository(repo):
        if repo == "acme/secret":
            raise answer_repository(repo, 404)
        return {"full_name": repo}

    monkeypatch.setattr("druks.services.github.client.get_public_repository", get_public_repository)
    await load_records(manifests, druks_db, "add_appless_repos", SITES)

    async with asgi_client(mount_app_files()) as client:
        public = await client.post(
            "/api/apps/add_appless_repos/actions/records/site/add", json={"repo": "acme/site"}
        )
        secret = await client.post(
            "/api/apps/add_appless_repos/actions/records/site/add", json={"repo": "acme/secret"}
        )

    assert public.status_code == 201
    assert secret.json()["detail"] == (
        "Druks cannot read the repository 'acme/secret'. It does not exist, or it is private, "
        "and Druks reads a private repository only through the GitHub App of the "
        "installation. Check the name, or connect the GitHub App and install it on the "
        "repository, and try again."
    )


async def test_an_add_refuses_a_value_that_is_no_repository_and_does_not_ask_github(
    manifests, declared_services, druks_db, github
):
    await load_records(manifests, druks_db, "add_bad_repos", SITES)
    values = ["banana", "https://github.com/acme/site", "acme//site", "/site", ""]

    async with asgi_client(mount_app_files()) as client:
        refused = [
            await client.post(
                "/api/apps/add_bad_repos/actions/records/site/add", json={"repo": value}
            )
            for value in values
        ]

    assert [
        (answer.json()["detail"][0]["loc"], answer.json()["detail"][0]["msg"]) for answer in refused
    ] == [
        (
            ["body", "repo"],
            f"'{value}' is no repository. Give it as 'owner/name', such as 'acme/site'.",
        )
        for value in values
    ]
    assert github == []


async def test_an_edit_reads_a_repository_that_it_gives_and_writes_the_name_that_github_gives(
    manifests, declared_services, druks_db, github
):
    records = await load_records(manifests, druks_db, "edit_repos", SITES)
    sites = records.Site.__table__

    async with asgi_client(mount_app_files()) as client:
        site = await client.post(
            "/api/apps/edit_repos/actions/records/site/add", json={"repo": "acme/site"}
        )
        edit = f"/api/apps/edit_repos/actions/records/site/{site.json()['id']}/edit"
        secret = await client.patch(edit, json={"repo": "acme/secret"})
        renamed = await client.patch(edit, json={"repo": "PyThOn/CPython"})
        reads = len(github)
        notes = await client.patch(edit, json={"notes": "Read it."})

    assert secret.status_code == 422
    assert (renamed.status_code, notes.status_code) == (200, 200)
    assert renamed.json()["message"] == "**python/cpython** saved."
    assert (await druks_db.execute(select(sites.c.repo, sites.c.notes))).all() == [
        ("python/cpython", "Read it.")
    ]
    assert len(github) == reads


async def test_a_start_reads_each_repository_that_it_gives_name_by_name(
    manifests, declared_services, druks_db, github
):
    await load_records(manifests, druks_db, "start_repos", SITES)
    compare = "/api/apps/start_repos/actions/workflows/compare_repos/start"

    async with asgi_client(mount_app_files()) as client:
        site = await client.post(
            "/api/apps/start_repos/actions/records/site/add", json={"repo": "acme/site"}
        )
        row = f"/api/apps/start_repos/actions/records/site/{site.json()['id']}"
        start = f"{row}/workflows/read_site/start"
        reads = len(github)
        from_the_row = await client.post(start)
        unread = len(github) == reads
        secret = await client.post(start, json={"repo": "acme/secret"})
        listed = await client.post(compare, json={"repos": ["acme/site", "PyThOn/CPython"]})
        one_secret = await client.post(compare, json={"repos": ["acme/site", "acme/secret"]})

    assert (from_the_row.status_code, listed.status_code) == (202, 202)
    assert unread
    assert (secret.status_code, one_secret.status_code) == (422, 422)
    assert "'acme/secret'" in one_secret.json()["detail"]
    assert github[-4:] == ["acme/site", "PyThOn/CPython", "acme/site", "acme/secret"]


def test_a_record_that_events_save_has_no_add_and_one_that_no_workflow_works_on_has_a_list(
    manifests, pinger
):
    (manifests / "hosts.yaml").write_text(
        APP_FILE.replace("peer_tracker", "add_routes") + SAVED_PINGS
    )

    loader.load_installed_apps()

    assert list(get_app("add_routes").operations()) == [
        "add_host",
        "list_host",
        "list_memo",
        "list_ping",
        "remove_host",
        "remove_ping",
    ]


async def test_an_event_gives_a_required_input_and_a_need_by_another_name(
    manifests, druks_db, pinger
):
    workflow = """
workflows:
  - name: notify
    runs:
      onEvent:
        pinger.pinged:
          inputs:
            reference: "{{ event.host }}"
    inputs:
      - {name: reference, type: text}
    needs: [reference]
    steps:
      - {name: send, run: "true"}
"""
    await load_records(manifests, druks_db, "ping_alerts", workflow)

    [start] = await EventDelivery.list_event_starts(druks_db, "pinger.pinged", {"host": "12345"})

    assert "reason" not in start
    assert start["inputs"] == {"reference": "12345"}


async def test_only_the_direct_start_takes_the_input_template_of_the_event(
    manifests, druks_db, pinger
):
    workflow = """
workflows:
  - name: notify
    record: Ping
    runs:
      onRecordAdd: true
      onEvent:
        pinger.pinged:
          inputs:
            owner: "{{ event.host }}"
    inputs:
      - {name: owner, type: text}
    steps:
      - {name: send, run: "true"}
"""
    await load_records(manifests, druks_db, "ping_starts", PINGS + workflow)

    added, direct = await EventDelivery.list_event_starts(
        druks_db, "pinger.pinged", {"host": "web", "owner": "Ana"}
    )

    assert added["inputs"] == {"owner": "Ana"}
    assert direct["inputs"] == {"owner": "web"}


@pytest.mark.parametrize(
    ("name", "run", "reason"),
    [
        ("bad_when", 'when: "{{ event.host }}"', "when"),
        ("failed_when", 'when: "{{ 1 / 0 }}"', "division by zero"),
        ("failed_subject", 'subject: "{{ 1 / 0 }}"', "division by zero"),
    ],
)
async def test_a_failed_when_or_subject_skips_one_workflow_and_logs_once(
    manifests, druks_db, pinger, caplog, name, run, reason
):
    workflows = f"""
records:
  - name: Host
    fields:
      - {{name: host, type: text, key: true}}
workflows:
  - name: inspect_host
    record: Host
    runs:
      onEvent:
        pinger.pinged:
          {run}
    steps:
      - {{name: inspect, run: "true"}}
  - name: notify
    runs:
      onEvent:
        pinger.pinged: {{}}
    steps:
      - {{name: send, run: "true"}}
"""
    records = await load_records(manifests, druks_db, name, workflows)
    await add_row(druks_db, records.Host, {"host": "web"})
    caplog.set_level("INFO", logger="druks.manifests.starts")

    [start] = await EventDelivery.list_event_starts(druks_db, "pinger.pinged", {"host": "web"})

    assert start["workflow"] == f"{name}.notify"
    [line] = caplog.messages
    assert (
        line.startswith("The event pinger.pinged did not start inspect_host: ") and reason in line
    )


PING_REPORTS = """
records:
  - name: Report
    fields:
      - {name: host, type: text, key: true}
      - {name: title, type: text}
      - {name: labels, type: text, many: true}
    saves:
      onEvent:
        pinger.pinged:
          when: "{{ event.owner != 'bot' and event.fields is defined }}"
          fields:
            host: "{{ event.host }}"
            title: "{{ event.owner }} on {{ event.host }}"
            labels: "{{ event.fields }}"
"""


async def test_a_save_joins_two_event_values_in_one_text(manifests, druks_db, pinger):
    records = await load_records(manifests, druks_db, "ping_titles", PING_REPORTS)

    await EventDelivery.list_event_starts(
        druks_db, "pinger.pinged", {"host": "web", "owner": "Ana", "fields": []}
    )

    assert await druks_db.scalar(select(records.Report.__table__.c.title)) == "Ana on web"


async def test_a_save_keeps_a_text_key_that_looks_like_a_number(manifests, druks_db, pinger):
    records = await load_records(manifests, druks_db, "ping_keys", PING_REPORTS)

    await EventDelivery.list_event_starts(
        druks_db, "pinger.pinged", {"host": "12345", "owner": "Ana", "fields": []}
    )

    assert await druks_db.scalar(select(records.Report.__table__.c.host)) == "12345"


async def test_a_save_keeps_the_list_of_one_expression(manifests, druks_db, pinger):
    records = await load_records(manifests, druks_db, "ping_labels", PING_REPORTS)
    ping = {"host": "web", "owner": "Ana", "fields": ["port", "time"]}

    await EventDelivery.list_event_starts(druks_db, "pinger.pinged", ping)

    assert await druks_db.scalar(select(records.Report.__table__.c.labels)) == ["port", "time"]


async def test_a_save_leaves_out_a_line_that_reads_a_missing_field(manifests, druks_db, pinger):
    records = await load_records(manifests, druks_db, "ping_updates", PING_REPORTS)
    await add_row(druks_db, records.Report, {"host": "web", "title": "First", "labels": ["port"]})

    await EventDelivery.list_event_starts(druks_db, "pinger.pinged", {"host": "web", "fields": []})

    report = records.Report.__table__.c
    assert (await druks_db.execute(select(report.title, report.labels))).one() == ("First", [])


async def test_lookup_reads_a_missing_owner_as_empty(manifests, druks_db, pinger):
    hosts = """
records:
  - name: Host
    fields:
      - {name: name, type: text, key: true}
      - {name: pings, type: Ping, many: true}
  - name: Ping
    fields:
      - {name: host, type: text, key: true}
    saves:
      in: Host.pings
      onEvent:
        pinger.pinged:
          lookup:
            Host.name: "{{ event.owner or event.host }}"
"""
    records = await load_records(manifests, druks_db, "host_pings", hosts)
    host = await add_row(druks_db, records.Host, {"name": "12345"})

    await EventDelivery.list_event_starts(druks_db, "pinger.pinged", {"host": "12345"})

    assert await druks_db.scalar(select(records.Ping.__table__.c._host_id)) == host


# A parcel is in the list of a shelf and in the list of a room, and its two links name both.
SHARED_LISTS = """
records:
  - name: Room
    fields:
      - {name: code, type: text, key: true}
      - {name: parcels, type: Parcel, many: true}
  - name: Shelf
    fields:
      - {name: code, type: text, key: true}
      - {name: parcels, type: Parcel, many: true}
  - name: Parcel
    fields:
      - {name: title, type: text, key: true}
      - {name: shelf, type: Shelf, editable: true}
      - {name: room, type: Room, editable: true}
    SAVES
workflows:
  - name: count_room
    record: Room
    runs:
      onRecordChange: [Room.parcels]
    steps:
      - {name: count, run: "true"}
  - name: count_shelf
    record: Shelf
    runs:
      onRecordChange: [Shelf.parcels]
    steps:
      - {name: count, run: "true"}
  - name: weigh_parcel
    record: Parcel
    runs:
      onRecordAdd: true
    inputs:
      - {name: shelf, optional: true}
      - {name: room, optional: true}
    steps:
      - {name: weigh, run: "true"}
"""


async def test_an_add_an_edit_and_a_remove_report_each_row_that_lists_the_row(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests, druks_db, "routed_lists", SHARED_LISTS.replace("SAVES", "")
    )
    for code in ("attic", "cellar"):
        await add_row(druks_db, records.Room, {"code": code})
    await add_row(druks_db, records.Shelf, {"code": "a1"})
    parcels = "/api/apps/routed_lists/actions/records/parcel"

    async with asgi_client(mount_app_files()) as client:
        added = await client.post(
            f"{parcels}/add", json={"title": "Dune", "shelf": "a1", "room": "attic"}
        )
        parcel = f"{parcels}/{added.json()['id']}"
        moved = await client.patch(f"{parcel}/edit", json={"room": "cellar", "shelf": None})
        removed = await client.delete(parcel)

    assert [run["workflow"] for run in added.json()["started"]] == [
        "weigh_parcel",
        "count_room",
        "count_shelf",
    ]
    # The edit takes the parcel from the attic and the shelf, and puts it in the cellar.
    assert [run["workflow"] for run in moved.json()["started"]] == [
        "count_room",
        "count_room",
        "count_shelf",
    ]
    assert [run["workflow"] for run in removed.json()["started"]] == ["count_room"]


async def test_a_save_in_a_list_reports_no_other_row_that_lists_the_new_row(
    manifests, druks_db, pinger
):
    saves = """saves:
      in: Shelf.parcels
      onEvent:
        pinger.pinged:
          lookup: {Shelf.code: "{{ event.host }}"}
          fields:
            title: Dune
            room: "{{ event.owner }}"
"""
    records = await load_records(
        manifests, druks_db, "saved_lists", SHARED_LISTS.replace("SAVES", saves)
    )
    room = await add_row(druks_db, records.Room, {"code": "attic"})
    shelf = await add_row(druks_db, records.Shelf, {"code": "a1"})

    starts = await EventDelivery.list_event_starts(
        druks_db, "pinger.pinged", {"host": "a1", "owner": "attic"}
    )

    table = records.Parcel.__table__
    [parcel] = (await druks_db.execute(select(table))).mappings().all()
    assert (parcel["_room_id"], parcel["_shelf_id"]) == (room, shelf)
    assert [(start["workflow"], start["row"]) for start in starts] == [
        ("saved_lists.count_shelf", shelf)
    ]


async def test_a_new_row_that_an_event_saves_in_a_list_reports_the_fields_that_it_fills(
    manifests, druks_db, pinger
):
    hosts = """
records:
  - name: Host
    fields:
      - {name: name, type: text, key: true}
      - {name: pings, type: Ping, many: true}
  - name: Ping
    fields:
      - {name: host, type: text, key: true}
      - {name: owner, type: text}
    saves:
      in: Host.pings
      onEvent:
        pinger.pinged:
          lookup: {Host.name: web}
workflows:
  - name: greet_owner
    record: Ping
    runs:
      onRecordChange: [Ping.owner]
    steps:
      - {name: greet, run: "true"}
"""
    records = await load_records(manifests, druks_db, "owned_pings", hosts)
    await add_row(druks_db, records.Host, {"name": "web"})

    with_owner = await EventDelivery.list_event_starts(
        druks_db, "pinger.pinged", {"host": "eu-1", "owner": "Ana"}
    )
    without = await EventDelivery.list_event_starts(druks_db, "pinger.pinged", {"host": "eu-2"})

    table = records.Ping.__table__
    ping = await druks_db.scalar(select(table.c.id).where(table.c.host == "eu-1"))
    assert [(start["workflow"], start["row"]) for start in with_owner] == [
        ("owned_pings.greet_owner", ping)
    ]
    assert without == []


async def test_a_row_that_two_lists_save_reports_each_field_that_changed(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests, druks_db, "twice_listed", SHARED_LISTS.replace("SAVES", "")
    )
    attic = await add_row(druks_db, records.Room, {"code": "attic"})
    cellar = await add_row(druks_db, records.Room, {"code": "cellar"})
    shelf = await add_row(druks_db, records.Shelf, {"code": "a1"})
    links = {"room": attic, "_room_id": attic, "shelf": shelf, "_shelf_id": shelf}
    parcel = await add_row(druks_db, records.Parcel, {"title": "Dune", **links})
    changed = Changes()

    for model, owner, row in (
        (records.Room, attic, {"title": "Dune", "room": "cellar"}),
        (records.Shelf, shelf, {"title": "Dune", "shelf": None}),
    ):
        field = model.record.fields_by_name["parcels"]
        await model.save_rows(
            druks_db, owner, field, [row], original=[], changed=changed, failure="The step 'sort'"
        )

    table = records.Parcel.__table__
    [stored] = (await druks_db.execute(select(table))).mappings().all()
    assert (stored["room"], stored["shelf"]) == (cellar, None)
    assert changed == {
        ("Parcel", parcel): {"Parcel", "Parcel.room", "Parcel.shelf"},
        ("Room", attic): {"Room", "Room.parcels"},
        ("Shelf", shelf): {"Shelf", "Shelf.parcels"},
    }


LABELED_HOSTS = """
records:
  - name: Host
    fields:
      - {name: name, type: text, key: true}
      - {name: label, type: text}
      - {name: pings, type: Ping, many: true}
  - name: Ping
    fields:
      - {name: host, type: text, key: true}
    saves:
      in: Host.pings
      onEvent:
        pinger.pinged:
          lookup:
            Host.label: "{{ event.owner }}"
workflows:
  - name: read_pings
    record: Host
    runs:
      onRecordChange: [Host.pings]
    steps:
      - {name: read, run: "true"}
"""


async def test_lookup_finds_the_owner_row_by_a_text_field(manifests, druks_db, pinger):
    records = await load_records(manifests, druks_db, "labeled_pings", LABELED_HOSTS)
    await add_row(druks_db, records.Host, {"name": "db", "label": "Bo"})
    host = await add_row(druks_db, records.Host, {"name": "web", "label": "Ana"})

    [start] = await EventDelivery.list_event_starts(
        druks_db, "pinger.pinged", {"host": "eu-1", "owner": "Ana"}
    )

    assert await druks_db.scalar(select(records.Ping.__table__.c._host_id)) == host
    assert (start["workflow"], start["row"]) == ("labeled_pings.read_pings", host)


@pytest.mark.parametrize(
    ("name", "owner", "reason"),
    [
        ("shared_labels", "Ana", "'Host.label' gives the value 'Ana', and it names more than one"),
        ("empty_labels", "", "the value of 'Host.label' for the owner row is empty."),
    ],
)
async def test_lookup_by_a_text_field_saves_nothing_without_one_owner_row(
    manifests, druks_db, pinger, caplog, name, owner, reason
):
    records = await load_records(manifests, druks_db, name, LABELED_HOSTS)
    await add_row(druks_db, records.Host, {"name": "web", "label": "Ana"})
    await add_row(druks_db, records.Host, {"name": "db", "label": "Ana"})
    await add_row(druks_db, records.Host, {"name": "cache", "label": ""})
    caplog.set_level("INFO", logger="druks.manifests.starts")

    assert (
        await EventDelivery.list_event_starts(
            druks_db, "pinger.pinged", {"host": "eu-1", "owner": owner}
        )
        == []
    )

    assert not await druks_db.scalar(select(records.Ping.__table__.c.host))
    [line] = caplog.messages
    assert line.startswith("The event pinger.pinged saved no Ping: ") and reason in line


@pytest.mark.parametrize(
    ("name", "save", "reason"),
    [
        ("bad_condition", 'when: "{{ event.host }}"', "when"),
        ("bad_title", 'fields: {title: "{{ 1 / (event.fields | length) }}"}', "division by zero"),
    ],
)
async def test_a_failed_template_skips_one_record_and_logs_once(
    manifests, druks_db, pinger, caplog, name, save, reason
):
    reports = f"""
records:
  - name: Report
    fields:
      - {{name: host, type: text, key: true}}
      - {{name: title, type: text}}
    saves:
      onEvent:
        pinger.pinged:
          {save}
  - name: Ping
    fields:
      - {{name: host, type: text, key: true}}
    saves:
      onEvent:
        pinger.pinged: {{}}
"""
    records = await load_records(manifests, druks_db, name, reports)
    caplog.set_level("INFO", logger="druks.manifests.starts")

    await EventDelivery.list_event_starts(druks_db, "pinger.pinged", {"host": "web", "fields": []})

    assert not await druks_db.scalar(select(records.Report.__table__.c.host))
    assert await druks_db.scalar(select(records.Ping.__table__.c.host)) == "web"
    [line] = caplog.messages
    assert line.startswith("The event pinger.pinged saved no Report: ") and reason in line


@pytest.mark.skipif(
    not os.environ.get("DRUKS_TEST_APP_FILE"),
    reason="DRUKS_TEST_APP_FILE names no App file to load",
)
async def test_a_peer_added_with_its_product_shows_among_the_peers_of_the_product(
    manifests, declared_services, druks_db
):
    shutil.copy(os.environ["DRUKS_TEST_APP_FILE"], manifests)
    loader.load_installed_apps()
    connection = await druks_db.connection()
    await connection.run_sync(change_file_tables)
    [app] = [app for app in app_registry.all() if app.has_app_file]

    async with asgi_client(mount_app_files()) as client:
        product = await client.post(
            f"/api/apps/{app.name}/actions/records/product/add", json={"repo": "getdruks/druks"}
        )
        peer = await client.post(
            f"/api/apps/{app.name}/actions/records/peer/add",
            json={"repo": "getdruks/drukbox", "product": "getdruks/druks"},
        )
        # ``product`` is an input of scout_peer named like a field, so the start needs
        # none.
        started = await client.post(
            f"/api/apps/{app.name}/actions/records/peer/{peer.json()['id']}/workflows/scout_peer/start"
        )

    assert {
        "add_peer",
        "add_product",
        "edit_product",
        "start_scout_peer",
        "start_scout_product",
    } <= set(app.operations())
    assert not {"edit_peer", "start_compare_peer"} & set(app.operations())
    assert started.status_code == 202
    table = sys.modules[f"{app.package}.manifest"].Peer.__table__
    owner = await druks_db.scalar(
        select(table.c["_product_id"]).where(table.c.id == peer.json()["id"])
    )
    assert owner == product.json()["id"]


POSTS = """
records:
  - name: Article
    label: Post
    columns: [name, status]
    fields:
      - {name: code, type: slug, key: true}
      - {name: name, title: true, editable: true}
      - {name: replies, type: Reply, many: true, label: Comments}
      - {name: drafts, type: Draft, many: true}
  - name: Reply
    fields:
      - {name: code, type: text, key: true}
      - {name: article, type: Article, editable: true}
  - name: Draft
    fields:
      - {name: text, type: text, key: true}
workflows:
  - name: write_post
    record: Article
    runs: {onDemand: true}
    steps:
      - {name: write, run: "true"}
"""


POST_LISTS = """
navigation: [Post, Conversation]
records:
  - name: Conversation
    fields:
      - {name: topic, type: text, key: true}
      - {name: posts, type: Post, many: true}
  - name: Post
    fields:
      - {name: code, type: slug, key: true}
      - {name: name, title: true}
      - {name: copies, type: Copy, many: true}
  - name: Copy
    fields:
      - {name: code, type: text, key: true}
      - {name: body, type: text, editable: true}
workflows:
  - name: publish
    record: Post
    steps:
      - {name: publish, run: "true"}
  - name: answer
    record: Conversation
    steps:
      - {name: answer, run: "true"}
"""


def test_navigation_puts_overview_first_then_the_lists_in_the_given_order(manifests):
    (manifests / "posts.yaml").write_text(
        APP_FILE.replace("peer_tracker", "post_order") + POST_LISTS
    )
    loader.load_installed_apps()

    pages = get_app("post_order").navigation_pages()

    assert [(page.route, page.label) for page in pages] == [
        ("/", "Overview"),
        ("/post", "Posts"),
        ("/conversation", "Conversations"),
    ]


def test_empty_navigation_lists_only_top_level_records_with_pages(manifests):
    (manifests / "posts.yaml").write_text(
        APP_FILE.replace("peer_tracker", "post_default") + "navigation: []\n" + POSTS
    )
    loader.load_installed_apps()

    [listing] = get_app("post_default").navigation_pages()
    assert (listing.route, listing.label) == ("/article", "Posts")


@pytest.mark.parametrize("name", ["Draft", "Unknown"])
def test_check_manifest_refuses_navigation_without_a_row_page(manifests, monkeypatch, name):
    path = manifests / "posts.yaml"
    path.write_text(APP_FILE + POSTS + f"navigation: [Article, {name}]\n")
    monkeypatch.setattr(sys, "argv", ["druks", "check", "manifest", "--no-lint", str(path)])

    with pytest.raises(SystemExit) as refused:
        cli.main()

    assert f"navigation.1: '{name}' names no view and no record with a page." in str(refused.value)


def test_navigation_refuses_a_second_link_to_the_same_list(manifests):
    path = manifests / "posts.yaml"
    path.write_text(APP_FILE + POSTS + "navigation: [Article, Article]\n")

    with pytest.raises(ManifestError, match="occurs twice in navigation"):
        check_manifests([path])


async def test_the_list_includes_posts_from_conversations_and_manual_adds(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_lists", POST_LISTS)
    owner = await add_row(druks_db, records.Conversation, {"topic": "Launch"})
    await add_row(druks_db, records.Post, {"code": "reply", "_conversation_id": owner})

    async with asgi_client(mount_app_files()) as client:
        await client.post(
            "/api/apps/post_lists/actions/records/post/add", json={"name": "First post"}
        )
        page = (await client.get("/api/apps/post_lists/pages/post")).json()

    _, rows = read_table(page, "post")
    assert {row[0][0] for row in rows} == {"First post", "Untitled Post"}


async def test_the_list_shows_the_newest_hundred_rows_without_a_table_title(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_hundred", POST_LISTS)
    codes = [f"post-{index}" for index in range(101)]
    await druks_db.execute(
        insert(records.Post.__table__), [{"code": code, "name": code} for code in codes]
    )

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/post_hundred/pages/post")).json()

    [table] = page["blocks"][0]["blocks"]
    assert not table["title"]
    assert page["listTotal"] == 101
    _, rows = read_table(page, "post")
    assert [row[0][0] for row in rows] == list(reversed(codes[1:]))


async def test_the_nearest_list_page_starts_the_path_of_a_row_and_its_copy(
    manifests, declared_services, druks_db
):
    proofread = '  - name: proofread\n    record: Copy\n    steps: [{name: read, run: "true"}]\n'
    records = await load_records(manifests, druks_db, "copy_path", POST_LISTS + proofread)
    owner = await add_row(druks_db, records.Conversation, {"topic": "Launch"})
    post = await add_row(
        druks_db, records.Post, {"code": "video", "name": "Launch video", "_conversation_id": owner}
    )
    copy = await add_row(druks_db, records.Copy, {"code": "first", "_post_id": post})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/copy_path/pages/post/{post}")).json()
        child = (await client.get(f"/api/apps/copy_path/pages/copy/{copy}")).json()

    conversations, launch = page["parents"]
    assert conversations["page"] == "list:conversation"
    assert launch["subject"] == {
        "subjectApp": "copy_path",
        "subjectType": "conversation",
        "subjectId": str(owner),
    }
    assert child["parents"][:2] == page["parents"]
    assert child["parents"][-1]["subject"] == {
        "subjectApp": "copy_path",
        "subjectType": "post",
        "subjectId": str(post),
    }
    assert page["blocks"][-1]["link"] == launch
    remove = child["blocks"][-1]
    assert remove["label"] == "Remove Copy"
    assert remove["link"] == child["parents"][-1]


def test_a_record_refuses_two_titles(manifests):
    path = manifests / "posts.yaml"
    two_titles = POSTS.replace(
        "      - {name: replies", "      - {name: other, title: true}\n      - {name: replies"
    )
    path.write_text(APP_FILE + two_titles)

    with pytest.raises(ManifestError, match="Keep 'title' on one field"):
        check_manifests([path])


def test_a_titled_record_needs_a_separate_key(manifests):
    path = manifests / "posts.yaml"
    path.write_text(APP_FILE + POSTS.replace("type: slug, key: true", "type: slug"))

    with pytest.raises(ManifestError, match="Give the record a separate text or slug key"):
        check_manifests([path])


def test_the_question_table_uses_the_key_when_the_title_is_empty():
    article = spec.Record(
        name="Article",
        fields=[
            spec.Field(name="code", type="slug", key=True),
            spec.Field(name="name", title=True),
        ],
    )
    posts = spec.Field(name="posts", type="Article", many=True)
    rows = [{"code": "launch", "name": "Launch video"}, {"code": "second", "name": ""}]

    _, [table] = get_asked([("posts", posts)], {"posts": rows}, {"Article": article}, {})

    assert table.to_markdown().splitlines() == [
        "| Name |",
        "| --- |",
        "| Launch video |",
        "| second |",
    ]


def test_a_question_shows_the_name_of_each_account_and_marks_a_removed_account():
    article = spec.Record(
        name="Article",
        fields=[
            spec.Field(name="code", type="slug", key=True),
            spec.Field(name="name", title=True),
            spec.Field(name="account", type="instagram"),
        ],
    )
    posts = spec.Field(name="posts", type="Article", many=True)
    account = spec.Field(name="account", type="instagram")
    rows = [
        {"code": "launch", "name": "Launch", "account": "201"},
        {"code": "second", "name": "Second", "account": "203"},
    ]

    _, [table, facts] = get_asked(
        [("posts", posts), ("account", account)],
        {"posts": rows, "account": "201"},
        {"Article": article},
        {"instagram": {"201": "studio"}},
    )

    assert table.to_markdown().splitlines() == [
        "| Name | Account |",
        "| --- | --- |",
        "| Launch | studio |",
        "| Second | Account removed |",
    ]
    assert facts.to_markdown() == "- **Account**: studio"


async def test_the_run_card_shows_the_row_title(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "post_message", POSTS)
    row_id = await add_row(druks_db, records.Article, {"code": "launch", "name": "Launch video"})
    post = await druks_db.get(records.Article, row_id)
    run = await seed_run(druks_db, kind="post_message.write_post", subject=post)

    assert (await get_run_card(run)).description == "Launch video"


async def test_the_run_card_of_a_task_shows_its_item_and_its_task_on_one_short_line(druks_db):
    short, long, unread = [
        await seed_run(druks_db, kind=RunTask.kind, input=task)
        for task in (
            {"task": "Check for new\nreleases.", "item": "acme/api"},
            {"task": "Check " * 30, "item": None},
            None,
        )
    ]

    cards = [await get_run_card(run) for run in (short, long, unread)]

    assert [card.description for card in cards] == [
        "acme/api · Check for new releases.",
        "Check " * 16 + "Che…",
        "",
    ]


async def test_the_list_opens_a_dialog_for_a_name_and_a_choice(
    manifests, declared_services, druks_db
):
    posts = POSTS.replace(
        "    runs: {onDemand: true}",
        """    runs: {onRecordAdd: true}
    inputs:
      - {name: stage, choices: [new, ready], default: new, optional: true}""",
    )
    await load_records(manifests, druks_db, "post_dialog", posts)
    app = get_app("post_dialog")
    async with asgi_client(mount_app_files()) as client:
        home = (await client.get("/api/apps/post_dialog/pages")).json()
        address = (await client.get("/api/apps/post_dialog/pages/article/add")).json()
        add = empty_add(home)
        operation = app.operations()[add["operation"]]
        added = await client.post(operation.path, json={"name": "Launch", "stage": "ready"})
        post_id = str(added.json()["id"])
        page = (await client.get("/api/apps/post_dialog/pages")).json()

    assert (add["label"], add["tone"], add["operation"]) == ("Add Post", "primary", "add_article")
    name, stage = add["fields"]
    assert (name["name"], name["field"]) == ("name", "text")
    assert (stage["name"], stage["field"], stage["value"]) == ("stage", "select", "new")
    # The address of the add gives the same form on a page.
    assert address["blocks"][0]["fields"] == add["fields"]
    [next_add] = page["controls"]
    assert next_add == add
    assert next_add["refresh"] == "page"
    assert added.json()["message"] == "**Launch** added."
    _, [row] = read_table(page, "article")
    assert row[0] == ("Launch", "article", post_id)


async def test_the_add_address_of_a_record_with_nothing_to_fill_in_has_a_page(
    manifests, declared_services, druks_db
):
    checks = """
records:
  - name: Check
    fields:
      - {name: result, type: text}
workflows:
  - name: run_check
    record: Check
    steps:
      - {name: read, run: "true"}
"""
    await load_records(manifests, druks_db, "bare_checks", checks)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/bare_checks/pages/check/add")).raise_for_status().json()

    [form] = page["blocks"]
    assert (page["title"], form["fields"]) == ("Add Check", [])
    assert form["action"]["operation"] == "add_check"


async def test_add_opens_a_page_and_returns_to_the_list_with_the_first_row(
    manifests, declared_services, druks_db
):
    posts = POSTS.replace(
        "    runs: {onDemand: true}",
        """    runs: {onRecordAdd: true}
    inputs:
      - {name: body, type: markdown, optional: true}""",
    )
    await load_records(manifests, druks_db, "post_new", posts)
    app = get_app("post_new")
    routes = {page.name: page.route for page in app.pages()}

    async with asgi_client(mount_app_files()) as client:
        home = (await client.get("/api/apps/post_new/pages")).json()
        add = empty_add(home)
        add_path = routes[add["page"]]
        form_page = (await client.get(f"/api/apps/post_new/pages{add_path}")).json()
        [form] = form_page["blocks"]
        action = form["action"]
        operation = app.operations()[action["operation"]]
        added = await client.post(operation.path, json={"name": "Launch"})
        post_id = str(added.json()["id"])
        listing = routes[action["link"]["page"]]
        page = (await client.get(f"/api/apps/post_new/pages{listing}")).json()
        home_after_add = (await client.get("/api/apps/post_new/pages")).json()
        post = (await client.get(f"/api/apps/post_new/pages/article/{post_id}")).json()

    assert add["tone"] == "primary"
    assert add["label"] == form_page["title"] == action["label"] == "Add Post"
    assert form["layout"] == "inplace"
    assert [field["name"] for field in form["fields"]] == ["name", "body"]
    assert form_page["parents"] == [action["link"]]
    assert not form_page["controls"]
    assert add["icon"] == "plus"
    assert form_page["forms"][action["operation"]]["page"]
    assert added.json()["message"] == "**Launch** added."
    _, [row] = read_table(page, "article")
    assert row[0] == ("Launch", "article", post_id)
    assert read_table(home_after_add, "article") == read_table(page, "article")
    assert post["title"] == "Launch"


async def test_remove_returns_to_the_list_with_the_row_that_stays(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_pair", POSTS)
    first = await add_row(druks_db, records.Article, {"code": "first"})
    second = await add_row(druks_db, records.Article, {"code": "second"})

    async with asgi_client(mount_app_files()) as client:
        home = (await client.get("/api/apps/post_pair/pages")).json()
        row = (await client.get(f"/api/apps/post_pair/pages/article/{second}")).json()
        remove = row["blocks"][-1]

        await client.delete(f"/api/apps/post_pair/actions/records/article/{second}")
        after = (await client.get("/api/apps/post_pair/pages")).json()

    _, rows = read_table(home, "article")
    assert len(rows) == 2
    assert remove["link"]["page"] == "list:article"
    assert next(blocks_of(after, "table"))["rows"][0]["cells"][0]["link"]["subject"] == {
        "subjectApp": "post_pair",
        "subjectType": "article",
        "subjectId": str(first),
    }


async def test_an_add_keeps_the_title_with_the_key_it_makes(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "post_add", POSTS)
    async with asgi_client(mount_app_files()) as client:
        added = await client.post(
            "/api/apps/post_add/actions/records/article/add", json={"name": "Pricing page"}
        )

    assert added.json()["key"] == "pricing-page"
    table = records.Article.__table__
    assert (await druks_db.execute(select(table.c.code, table.c.name))).one() == (
        "pricing-page",
        "Pricing page",
    )


async def test_an_edit_names_the_row_by_its_new_title(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "post_edit", POSTS)
    post = await add_row(druks_db, records.Article, {"code": "launch", "name": "Launch video"})

    async with asgi_client(mount_app_files()) as client:
        saved = await client.patch(
            f"/api/apps/post_edit/actions/records/article/{post}/edit", json={"name": "Launch day"}
        )
        overview = (await client.get(f"/api/apps/post_edit/pages/article/{post}")).json()

    assert saved.json()["message"] == "**Launch day** saved."
    assert overview["title"] == "Launch day"


async def test_an_edit_from_an_older_page_keeps_the_new_title(
    manifests, declared_services, druks_db
):
    posts = POSTS.replace(
        "      - {name: replies",
        "      - {name: direction, type: text, editable: true}\n      - {name: replies",
    )
    records = await load_records(manifests, druks_db, "post_partial_edit", posts)
    post = await add_row(
        druks_db, records.Article, {"code": "launch", "name": "Launch video", "direction": "Draft"}
    )
    path = f"/api/apps/post_partial_edit/actions/records/article/{post}/edit"

    async with asgi_client(mount_app_files()) as client:
        await client.patch(path, json={"name": "Launch day"})
        await client.patch(path, json={"direction": "Show the product"})

    table = records.Article.__table__
    assert (await druks_db.execute(select(table.c.name, table.c.direction))).one() == (
        "Launch day",
        "Show the product",
    )


async def test_a_missing_row_page_uses_the_record_label(manifests, declared_services, druks_db):
    await load_records(manifests, druks_db, "missing_post", POSTS)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/missing_post/pages/article/42")).json()

    assert page["title"] == "This Post is not here"


async def test_a_remove_names_the_row_by_title(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "post_remove", POSTS)
    post = await add_row(druks_db, records.Article, {"code": "launch", "name": "Launch video"})

    async with asgi_client(mount_app_files()) as client:
        removed = await client.delete(f"/api/apps/post_remove/actions/records/article/{post}")

    assert removed.json()["message"] == "**Launch video** removed."


async def test_a_start_names_the_row_by_title(manifests, declared_services, druks_db, monkeypatch):
    records = await load_records(manifests, druks_db, "post_start", POSTS)
    post = await add_row(druks_db, records.Article, {"code": "launch", "name": "Launch video"})
    monkeypatch.setattr(get_workflow("post_start.write_post"), "start", AsyncMock(return_value="1"))

    async with asgi_client(mount_app_files()) as client:
        started = await client.post(
            f"/api/apps/post_start/actions/records/article/{post}/workflows/write_post/start"
        )

    assert started.json()["message"] == "“Write post” started for “Launch video”."


async def test_a_title_keeps_unicode_letters_and_digits_and_groups_separators(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "post_letters", POSTS)
    async with asgi_client(mount_app_files()) as client:
        added = await client.post(
            "/api/apps/post_letters/actions/records/article/add",
            json={"name": "  ÉTÉ_ / 東京! 42..."},
        )

    assert added.json()["key"] == "été-東京-42"


async def test_a_title_needs_a_letter_or_digit(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "post_empty", POSTS)
    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(
            "/api/apps/post_empty/actions/records/article/add", json={"name": "!? —"}
        )

    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"] == ["body", "name"]
    assert not (await druks_db.scalars(select(records.Article))).all()


async def test_a_title_must_fit_the_limit_of_the_key(manifests, declared_services, druks_db):
    posts = POSTS.replace("type: slug, key: true", "type: slug, key: true, maxLength: 3")
    records = await load_records(manifests, druks_db, "post_limit", posts)
    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(
            "/api/apps/post_limit/actions/records/article/add", json={"name": "Page"}
        )
        # The signs of a title count as one hyphen in the key.
        added = await client.post(
            "/api/apps/post_limit/actions/records/article/add", json={"name": "A / B"}
        )

    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"] == ["body", "name"]
    assert added.status_code == 201
    assert (await druks_db.scalars(select(records.Article.__table__.c.code))).all() == ["a-b"]


async def test_a_duplicate_key_marks_the_title_and_keeps_the_first_row(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_duplicate", POSTS)
    await add_row(druks_db, records.Article, {"code": "pricing-page", "name": "Pricing page"})
    async with asgi_client(mount_app_files()) as client:
        refused = await client.post(
            "/api/apps/post_duplicate/actions/records/article/add", json={"name": "Pricing / PAGE"}
        )

    assert refused.status_code == 409
    [issue] = refused.json()["detail"]
    assert issue["loc"] == ["body", "name"]
    assert issue["msg"] == "A Post with this name exists. Give another name."
    assert issue["link"]["label"] == "Open “Pricing page”"
    assert issue["link"]["page"] == "article"
    assert (await druks_db.scalars(select(records.Article.__table__.c.name))).all() == [
        "Pricing page"
    ]


async def test_an_add_reports_only_a_repeated_key_as_a_duplicate(
    manifests, declared_services, druks_db, monkeypatch
):
    await load_records(manifests, druks_db, "post_refusal", POSTS)
    # The table refuses a row with no key. No other row has this name.
    monkeypatch.setattr(RecordRow, "get_link_columns", AsyncMock(return_value={"code": None}))

    async with asgi_client(mount_app_files()) as client:
        with pytest.raises(IntegrityError, match="not-null"):
            await client.post(
                "/api/apps/post_refusal/actions/records/article/add", json={"name": "Pricing page"}
            )


async def test_an_add_with_a_time_ahead_sets_its_timer(manifests, declared_services, druks_db):
    talks = """
records:
  - name: Talk
    fields:
      - {name: title, type: text, key: true}
      - {name: due, type: time}
workflows:
  - name: remind
    record: Talk
    runs: {onSchedule: due, onRecordAdd: true}
    inputs:
      - {name: due, type: time}
    steps:
      - {name: count, run: "true"}
"""
    await load_records(manifests, druks_db, "timed_adds", talks)
    due = (datetime.now(UTC) + timedelta(days=3)).replace(microsecond=0)

    async with asgi_client(mount_app_files()) as client:
        added = await client.post(
            "/api/apps/timed_adds/actions/records/talk/add",
            json={"title": "Dune", "due": due.isoformat()},
        )

    timers = select(workflow_status.c.workflow_uuid).where(
        workflow_status.c.workflow_uuid.startswith(f"{TIMER_WORKFLOW}:timed_adds.")
    )
    assert (await druks_db.scalars(timers)).all() == [
        f"{TIMER_WORKFLOW}:timed_adds.remind:{added.json()['id']}:{due.isoformat()}"
    ]


async def test_an_edit_reports_only_a_repeated_key_as_a_duplicate(
    manifests, declared_services, druks_db, monkeypatch
):
    records = await load_records(manifests, druks_db, "post_edit_refusal", POSTS)
    post = await add_row(druks_db, records.Article, {"code": "first", "name": "Launch video"})
    # The table refuses the edit, and no other row has the key of this one.
    refusal = IntegrityError("UPDATE", {}, ForeignKeyViolation())
    monkeypatch.setattr(RecordRow, "update_row", AsyncMock(side_effect=refusal))

    async with asgi_client(mount_app_files()) as client:
        with pytest.raises(IntegrityError):
            await client.patch(
                f"/api/apps/post_edit_refusal/actions/records/article/{post}/edit",
                json={"name": "Pricing page"},
            )


@pytest.mark.parametrize(
    ("action", "method", "path"),
    [
        ("insert_columns", "POST", "/add"),
        ("update_row", "PATCH", "/{row}/edit"),
        ("remove_rows", "DELETE", "/{row}"),
        ("select_rows", "GET", ""),
    ],
)
async def test_each_action_answers_a_refusal_with_the_status_of_the_refusal(
    manifests, declared_services, druks_db, monkeypatch, action, method, path
):
    app = f"refused_{action}"
    records = await load_records(manifests, druks_db, app, POSTS)
    post = await add_row(druks_db, records.Article, {"code": "first", "name": "Launch video"})
    refusal = RowNotFoundError("The row is gone.")
    monkeypatch.setattr(RecordRow, action, Mock(side_effect=refusal))

    async with asgi_client(mount_app_files()) as client:
        answer = await client.request(
            method,
            f"/api/apps/{app}/actions/records/article{path.format(row=post)}",
            json={"name": "Pricing page"} if method in ("POST", "PATCH") else None,
        )

    assert (answer.status_code, answer.json()) == (
        404,
        {"error": "HTTP_404", "detail": "The row is gone."},
    )


@pytest.mark.parametrize(
    ("name", "columns", "shown"),
    [
        ("post_title_last", "[status, name]", ["Name"]),
        ("post_title_left_out", "[status, code]", ["Name"]),
    ],
)
async def test_a_title_leads_even_when_the_columns_leave_it_out(
    manifests, declared_services, druks_db, name, columns, shown
):
    posts = POSTS.replace("columns: [name, status]", f"columns: {columns}")
    records = await load_records(manifests, druks_db, name, posts)
    post = await add_row(druks_db, records.Article, {"code": "first", "name": "Launch video"})

    async with asgi_client(mount_app_files()) as client:
        home = (await client.get(f"/api/apps/{name}/pages")).json()

    columns, rows = read_table(home, "article")
    assert columns == shown
    assert ("Launch video", "article", str(post)) in [row[shown.index("Name")] for row in rows]


async def test_a_missing_title_keeps_the_key_below_the_fallback(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_names", POSTS)
    first = await add_row(druks_db, records.Article, {"code": "first", "name": "Launch video"})
    last = await add_row(druks_db, records.Article, {"code": "second", "name": ""})

    async with asgi_client(mount_app_files()) as client:
        home = (await client.get("/api/apps/post_names/pages")).json()
        page = (await client.get(f"/api/apps/post_names/pages/article/{last}")).json()

    assert home["title"] == "Posts"
    columns, rows = read_table(home, "article")
    assert columns == ["Name"]
    assert [row[0] for row in rows] == [
        ("Untitled Post", "article", str(last)),
        ("Launch video", "article", str(first)),
    ]
    assert (page["title"], page["description"]) == ("Untitled Post", "Code second")


async def test_a_listed_row_with_no_page_or_key_names_its_empty_title_field(
    manifests, declared_services, druks_db
):
    posts = POSTS.replace("name: text, type: text, key: true", "name: text, title: true")
    posts = posts.replace("name: write,", "name: write, outputs: [{name: drafts}],")
    records = await load_records(manifests, druks_db, "post_drafts", posts)
    post = await add_row(druks_db, records.Article, {"code": "launch"})
    await add_row(druks_db, records.Draft, {"_article_id": post})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/post_drafts/pages/article/{post}/drafts")).json()

    _, rows = read_table(page, "list_drafts")
    assert rows == [["Untitled Draft"]]


async def test_a_listed_detail_shows_the_title_in_place_of_the_key(
    manifests, declared_services, druks_db
):
    posts = POSTS.replace(
        "      - {name: text,", "      - {name: name, title: true}\n      - {name: text,"
    )
    records = await load_records(manifests, druks_db, "post_details", posts)
    post = await add_row(druks_db, records.Article, {"code": "launch"})
    await add_row(druks_db, records.Draft, {"_article_id": post, "text": "first", "name": "Intro"})
    await add_row(druks_db, records.Draft, {"_article_id": post, "text": "second", "name": ""})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/post_details/pages/article/{post}/drafts")).json()

    [table] = page["blocks"][0]["blocks"]
    assert page["listLayout"] == "sheet"
    assert [row["cells"][0]["text"] for row in table["rows"]] == ["Intro", "Untitled Draft"]


async def read_reply_page(manifests, session, name):
    """The page of a reply and the id of the post that lists it."""
    records = await load_records(manifests, session, name, POSTS)
    post = await add_row(session, records.Article, {"code": "launch", "name": "Launch video"})
    reply = await add_row(
        session, records.Reply, {"code": "one", "article": post, "_article_id": post}
    )
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/{name}/pages/reply/{reply}")).json()
    return page, post


async def test_a_select_shows_the_title_sends_the_stored_key_and_opens_the_chosen_row(
    manifests, declared_services, druks_db
):
    page, post = await read_reply_page(manifests, druks_db, "post_select")

    _, fields = read_row_form(page)
    [option] = fields["article"]["options"]
    assert (option["label"], option["value"], fields["article"]["value"]) == (
        "Launch video",
        "launch",
        "launch",
    )
    # While nobody edits, the shell shows the chosen option as this link.
    assert option["link"]["subject"] == {
        "subjectApp": "post_select",
        "subjectType": "article",
        "subjectId": str(post),
    }


async def test_a_select_distinguishes_equal_titles_by_key(manifests, declared_services, druks_db):
    records = await load_records(manifests, druks_db, "post_options", POSTS)
    for code in ("spring", "autumn"):
        post = await add_row(druks_db, records.Article, {"code": code, "name": "Launch video"})
    reply = await add_row(
        druks_db, records.Reply, {"code": "one", "article": post, "_article_id": post}
    )
    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/post_options/pages/reply/{reply}")).json()
    _, fields = read_row_form(page)
    assert [option["label"] for option in fields["article"]["options"]] == [
        "Launch video · autumn",
        "Launch video · spring",
    ]


async def test_a_move_that_would_duplicate_a_name_does_not_report_the_hidden_key(
    manifests, declared_services, druks_db
):
    posts = POSTS.replace(
        "      - {name: article,", "      - {name: name, title: true}\n      - {name: article,"
    )
    records = await load_records(manifests, druks_db, "post_move", posts)
    replies = {}

    for code in ["first", "second"]:
        post = await add_row(druks_db, records.Article, {"code": code})
        replies[code] = await add_row(
            druks_db,
            records.Reply,
            {"code": "one", "name": "My reply", "article": post, "_article_id": post},
        )

    async with asgi_client(mount_app_files()) as client:
        reply = replies["second"]
        refused = await client.patch(
            f"/api/apps/post_move/actions/records/reply/{reply}/edit", json={"article": "first"}
        )

    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "The list that the edit moves the Reply to has a Reply with this name. Link another row."
    )


async def test_each_tab_counts_only_the_rows_in_each_list_of_its_owner(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_tabs", POSTS)
    post = await add_row(
        druks_db, records.Article, {"code": "getdruks/druks", "name": "Launch video"}
    )
    await add_row(druks_db, records.Reply, {"code": "one", "_article_id": post})
    await add_row(druks_db, records.Reply, {"code": "other"})
    app = get_app("post_tabs")
    overview = next(page for page in app.pages() if page.name == "article")
    routes = [overview, *overview.children]
    assert [route.label for route in routes] == ["Overview", "Comments", "Drafts"]

    async with asgi_client(mount_app_files()) as client:
        for route in routes:
            path = route.get_path({"row_id": str(post)})
            page = (await client.get(f"/api/apps/post_tabs/pages{path}")).json()
            assert page["tabCounts"] == {"article.replies": 1, "article.drafts": 0}
            assert page["title"] == "Launch video"


async def test_a_list_named_activity_keeps_its_address_beside_the_activity_tab(
    manifests, declared_services, druks_db
):
    posts = POSTS.replace("name: replies", "name: activity").replace(
        'name: write, run: "true"', 'name: write, run: "true", announce: "Saved."'
    )
    await load_records(manifests, druks_db, "post_activity", posts)

    overview = next(page for page in get_app("post_activity").pages() if page.name == "article")

    assert [(tab.label, tab.path) for tab in overview.children] == [
        ("Comments", "/activity"),
        ("Drafts", "/drafts"),
        ("Activity", "/row-activity"),
    ]


async def test_a_row_offers_its_start_in_the_header_and_remove_at_the_end(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_controls", POSTS)
    post = await add_row(druks_db, records.Article, {"code": "launch", "name": "Launch video"})
    path = f"/api/apps/post_controls/pages/article/{post}"

    async with asgi_client(mount_app_files()) as client:
        overview = (await client.get(path)).json()
        comments = (await client.get(f"{path}/replies")).json()

    edit, start = overview["controls"]
    assert edit["arguments"]["edit"] == "1"

    assert (start["block"], start["operation"], start["fields"]) == (
        "action",
        "start_write_post",
        [],
    )
    form, _ = read_row_form(overview)
    remove = overview["blocks"][-1]
    assert (remove["label"], remove["tone"], remove["confirm"]) == (
        "Remove Post",
        "danger",
        "You cannot undo this.",
    )
    assert overview["forms"][remove["operation"]]["title"] == "Remove Launch video?"
    save = form["action"]
    assert (save["operation"], save["arguments"], save["link"]) == (
        "edit_article",
        {"row_id": str(post)},
        None,
    )
    assert [button["operation"] for button in comments["controls"]] == ["start_write_post"]


async def test_a_row_without_editable_fields_keeps_remove_on_overview(
    manifests, declared_services, druks_db
):
    posts = POSTS.replace(", editable: true", "")
    records = await load_records(manifests, druks_db, "post_read", posts)
    post = await add_row(druks_db, records.Article, {"code": "launch"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/post_read/pages/article/{post}")).json()

    assert [control["label"] for control in page["controls"]] == ["Write post"]
    assert page["blocks"][-1]["label"] == "Remove Post"


async def test_an_empty_list_tab_names_the_list_in_the_table_and_empty_message(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_empty_list", POSTS)
    post = await add_row(druks_db, records.Article, {"code": "launch"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/post_empty_list/pages/article/{post}/replies")).json()

    [table] = page["blocks"][0]["blocks"]
    assert (table["block"], table["title"]) == ("empty_state", "No Replys yet")


PAGE_RECORDS = """
records:
  - name: Peer
    fields:
      - {name: repo, type: repository, key: true}
      - {name: title, type: text, editable: true}
      - {name: profile, type: markdown}
      - {name: score, type: number, editable: true}
      - {name: product, type: Product, editable: true}
      - {name: tags, type: text, many: true, editable: true}
      - {name: features, type: Feature, many: true}
  - name: Product
    fields:
      - {name: name, type: slug, key: true}
  - name: Feature
    fields:
      - {name: title, type: text, key: true}
      - {name: size, type: number}
workflows:
  - name: compare_peer
    record: Peer
    label: Compare again
    runs:
      onDemand: true
    inputs:
      - {name: depth, type: number, optional: true, default: 2}
      - {name: score}
    steps:
      - {name: compare, run: "true"}
  - name: watch_peer
    record: Peer
    steps:
      - {name: watch, run: "true"}
  - name: watch_product
    record: Product
    steps:
      - {name: watch, run: "true"}
"""


def read_row_form(page):
    """The edit form of the row and its inputs by name."""
    form = page["editForm"]
    return form, {entry["name"]: entry for entry in form["fields"]}


def read_question_card(page):
    """The first block of the page of a row, or of its left column when it has two."""
    first = page["blocks"][0]
    if first["block"] == "columns":
        first = first["blocks"][0]["blocks"][0]
    return first


def read_cells(table):
    """Each row of ``table`` as its cells, a cell as its text, number or time, and the
    link of a cell with its address or its subject."""
    rows = []
    for row in table["rows"]:
        cells = []
        for cell in row["cells"]:
            if type(cell) is list:
                cells.append([chip["text"] for chip in cell])
                continue
            shown = cell.get("text", cell.get("number", cell.get("when", cell["value"])))
            if cell.get("link"):
                shown = (shown, cell["link"]["url"] or cell["link"]["subject"]["subjectId"])
            cells.append(shown)
        rows.append(cells)
    return rows


@contextlib.asynccontextmanager
async def open_peer_page(manifests, druks_db, name):
    records = await load_records(manifests, druks_db, name, PAGE_RECORDS)
    product = await add_row(druks_db, records.Product, {"name": "druks"})
    peer = await add_row(
        druks_db,
        records.Peer,
        {
            "repo": "getdruks/druks",
            "title": "Druks",
            "profile": "# Druks",
            "score": 12,
            "product": product,
            "tags": ["fast", "small"],
        },
    )
    await add_row(druks_db, records.Feature, {"title": "Runs", "size": 3, "_peer_id": peer})
    await add_row(druks_db, records.Feature, {"title": "Pages", "_peer_id": peer})

    async with call_as(await Account.get_or_create(druks_db, "ana@example.com")) as client:
        yield client, f"/api/apps/{name}/pages/peer/{peer}"


async def test_overview_shows_details_as_one_form_with_a_fact_for_the_field_that_nobody_edits(
    manifests, declared_services, druks_db
):
    async with open_peer_page(manifests, druks_db, "row_page") as (client, path):
        page = (await client.get(path)).json()

    assert (page["title"], page["description"]) == ("getdruks/druks", "")
    assert page["parents"][0]["label"] == "Peers"
    assert not list(blocks_of(page, "gate_controls"))
    assert [section["title"] for section in blocks_of(page, "section")] == [
        "Profile",
        "Details",
        "Features",
    ]
    form = page["editForm"]
    card = next(blocks_of(page, "section"))

    assert (form["layout"], form["title"]) == ("inplace", "")
    # The repo already names the page.
    fields = form["fields"]
    assert [(field["name"], field["value"]) for field in fields] == [
        ("title", "Druks"),
        ("score", 12),
        ("product", "druks"),
        ("tags", "fast\nsmall"),
    ]
    assert (card["title"], card["blocks"][0]["text"]) == ("Profile", "# Druks")


async def test_the_features_tab_shows_each_feature_and_its_size(
    manifests, declared_services, druks_db
):
    async with open_peer_page(manifests, druks_db, "row_features") as (client, path):
        page = (await client.get(f"{path}/features")).json()

    [features] = page["blocks"][0]["blocks"]
    # A Feature is no subject, so its key opens no page and it has no status.
    assert read_cells(features) == [["Runs", 3], ["Pages", ""]]


async def test_overview_offers_one_start_action_with_its_inputs(
    manifests, declared_services, druks_db
):
    async with open_peer_page(manifests, druks_db, "row_start") as (client, path):
        page = (await client.get(path)).json()

    edit, start = page["controls"]
    assert edit["label"] == "Edit Peer"
    assert (start["block"], start["label"]) == ("action", "Compare again")
    inputs = page["forms"][start["operation"]]["inputs"]
    assert inputs["score"]["fromRow"]
    assert "fromRow" not in inputs["depth"]
    assert [
        (field["name"], field["value"], field["isRequired"], field["helpText"])
        for field in start["fields"]
    ] == [
        ("depth", 2, False, ""),
        ("score", 12, False, ""),
    ]


async def test_start_lists_only_the_on_demand_workflows_of_this_row(
    manifests, declared_services, druks_db
):
    # A person can also start the workflow of the other record, on its own rows.
    on_product = "    record: Product\n"
    workflows = (
        PAGE_RECORDS.replace(on_product, on_product + "    runs: {onDemand: true}\n")
        + """
  - name: scout_peer
    record: Peer
    runs: {onDemand: true}
    steps:
      - {name: scout, run: "true"}
"""
    )
    records = await load_records(manifests, druks_db, "peer_menu", workflows)
    peer = await add_row(druks_db, records.Peer, {"repo": "acme/site"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/peer_menu/pages/peer/{peer}")).json()

    compare, scout = page["controls"]
    assert compare["tone"] == scout["tone"] == "default"
    assert [item["label"] for item in (compare, scout)] == ["Compare again", "Scout peer"]
    [start] = blocks_of(page, "callout")
    assert start["controls"][0]["label"] == "Edit Peer"
    assert [field["name"] for field in compare["fields"]] == ["depth", "score"]
    assert (scout["operation"], scout["arguments"], scout["fields"]) == (
        "start_scout_peer",
        {"row_id": str(peer)},
        [],
    )


async def test_an_editable_markdown_is_a_field_of_the_form_and_the_key_is_its_fact(
    manifests, declared_services, druks_db
):
    peers = PAGE_RECORDS.replace("type: markdown}", "type: markdown, editable: true}")
    records = await load_records(manifests, druks_db, "peer_edit", peers)
    peer = await add_row(druks_db, records.Peer, {"repo": "acme/site", "profile": "## Site"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/peer_edit/pages/peer/{peer}")).json()

    form, fields = read_row_form(page)
    assert (fields["profile"]["isMarkdown"], fields["profile"]["value"]) == (True, "## Site")
    assert [entry["label"] for entry in form["fields"] if "field" not in entry] == []
    # The form shows the text, so the page has no second card for it.
    assert next(blocks_of(page, "markdown"))["text"] == "## Site"


EDITABLE_PEERS = """
records:
  - name: Product
    fields:
      - {name: name, type: slug, key: true}
      - {name: favorite, type: Peer}
      - {name: peers, type: Peer, many: true}
  - name: Peer
    fields:
      - {name: repo, type: text, key: true}
      - {name: title, type: text, editable: true}
      - {name: features, type: Feature, many: true}
  - name: Feature
    fields:
      - {name: title, type: text, key: true}
workflows:
  - name: compare
    record: Product
    steps:
      - {name: compare, run: "true"}
"""


async def test_a_list_page_shows_editable_rows_without_a_workflow(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests, druks_db, "editable_home", "navigation: [Peer]\n" + EDITABLE_PEERS
    )
    peer = await add_row(druks_db, records.Peer, {"repo": "acme/site", "title": "Site"})

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/editable_home/pages/peer")).json()

    assert not page["controls"]
    assert not page["blocks"][0]["follows"]
    assert read_table(page, "peer") == (
        ["Repo", "Title", "Features"],
        [[("acme/site", "peer", str(peer)), "Site", []]],
    )


async def test_an_editable_row_without_a_workflow_shows_its_fields_in_one_form(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "editable_row", EDITABLE_PEERS)
    peer = await add_row(druks_db, records.Peer, {"repo": "acme/site", "title": "Site"})
    await add_row(druks_db, records.Feature, {"title": "Pages", "_peer_id": peer})

    async with asgi_client(mount_app_files()) as client:
        path = f"/api/apps/editable_row/pages/peer/{peer}"
        page = (await client.get(path)).json()

    assert page["tabCounts"] == {"peer.features": 1}
    section = next(
        block for block in blocks_of(page, "section") if block["name"] == "list_features"
    )
    assert section["count"] == 1
    assert page["controls"][0]["label"] == "Edit Peer"
    edit = page["editForm"]

    [field] = edit["fields"]
    assert page["title"] == "acme/site"
    assert (field["name"], field["value"]) == ("title", "Site")
    # No workflow works on a peer, so nothing removes one.
    assert (edit["action"]["operation"], edit["extraActions"]) == ("edit_peer", [])


async def test_a_link_and_a_listed_key_open_an_editable_row_without_a_workflow(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "editable_links", EDITABLE_PEERS)
    product = await add_row(druks_db, records.Product, {"name": "druks"})
    peer = await add_row(druks_db, records.Peer, {"repo": "acme/site", "_product_id": product})
    await druks_db.execute(update(records.Product.__table__).values(favorite=peer))

    async with asgi_client(mount_app_files()) as client:
        listing = (await client.get("/api/apps/editable_links/pages/product")).json()
        _, [row] = read_table(listing, "product")
        key, record, row_id = row[1]
        linked = (await client.get(f"/api/apps/editable_links/pages/{record}/{row_id}")).json()
        page = (await client.get(f"/api/apps/editable_links/pages/product/{product}/peers")).json()

    assert [section["name"] for section in listing["blocks"]] == ["product"]
    assert linked["title"] == key == "acme/site"
    [peers] = page["blocks"][0]["blocks"]
    assert read_cells(peers) == [[("acme/site", str(peer)), "", []]]


async def test_only_records_with_a_workflow_or_an_editable_field_have_a_page(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "editable_pages", EDITABLE_PEERS)
    app = get_app("editable_pages")

    assert {page.route for page in app.pages()} == {
        "/product",
        "/product/add",
        "/product/{row_id}",
        "/product/{row_id}/peers",
        "/peer/{row_id}",
        "/peer/{row_id}/features",
    }
    assert [subject.subject_type for subject in app.subjects()] == ["product"]


LISTED_PEERS = """
records:
  - name: Product
    fields:
      - {name: name, type: slug, key: true}
      - {name: peers, type: Peer, many: true}
  - name: Peer
    fields:
      - {name: repo, type: text, key: true}
      - {name: product, type: Product}
workflows:
  - name: watch_product
    record: Product
    steps:
      - {name: watch, run: "true"}
  - name: compare_peer
    record: Peer
    runs:
      onRecordAdd: true
    inputs:
      - {name: product}
    steps:
      - {name: compare, run: "true"}
"""


async def test_a_listed_row_shows_its_key_and_the_values_outside_the_columns(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests,
        druks_db,
        "listed_details",
        """
records:
  - name: Product
    fields:
      - {name: name, type: text, key: true}
      - {name: title, type: text, editable: true}
      - {name: peers, type: Peer, many: true}
  - name: Peer
    columns: [rank, repo]
    fields:
      - {name: repo, type: text, key: true}
      - {name: rank, type: number}
      - {name: summary, type: text, label: Notes}
      - {name: comparison, type: markdown}
      - {name: reason, type: text}
      - {name: score, type: number}
      - {name: published, type: boolean}
      - {name: product, type: Product}
""",
    )
    product = await add_row(druks_db, records.Product, {"name": "desk [blue]"})
    peer = await add_row(
        druks_db,
        records.Peer,
        {
            "_product_id": product,
            "repo": "acme/site",
            "rank": 3,
            "summary": "Use * for all.",
            "comparison": "**Faster** on a phone.",
            "reason": "https://www.linkedin.com/posts/druks_gates-1",
            "score": 0,
            "published": False,
            "product": product,
        },
    )

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/listed_details/pages/product/{product}/peers")).json()

    [table] = page["blocks"][0]["blocks"]
    [row] = table["rows"]
    assert row["key"] == str(peer)
    assert page["listLayout"] == "sheet"
    assert [cell.get("text", cell.get("number")) for cell in row["cells"]] == [
        "acme/site",
        3,
        "Use * for all.",
        "**Faster** on a phone.",
        "https://www.linkedin.com/posts/druks_gates-1",
        0,
        "No",
    ]
    assert not row["detail"]


async def test_the_owner_tab_keeps_its_add_form_with_the_owner_link(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "listed_peers", LISTED_PEERS)
    product = await add_row(druks_db, records.Product, {"name": "druks"})
    peer = await add_row(
        druks_db,
        records.Peer,
        {"repo": "acme/site", "product": product, "_product_id": product},
    )

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/listed_peers/pages/product/{product}/peers")).json()

    listed = next(section for section in page["blocks"] if section["name"] == "list_peers")
    # A run on a peer moves the status in the list, so the list follows each peer.
    assert listed["follows"] == {
        "subjectApp": "listed_peers",
        "subjectType": "peer",
        "subjectId": "",
    }
    [table] = listed["blocks"]
    assert read_cells(table)[0][0] == ("acme/site", str(peer))
    add = next(control for control in page["controls"] if control["label"] == "Add Peer")
    assert [field["name"] for field in add["fields"]] == ["repo"]
    assert add["arguments"] == {"product": "druks"}


async def test_an_owner_tab_has_no_add_when_the_form_cannot_name_the_owner(
    manifests, declared_services, druks_db
):
    records = await load_records(
        manifests,
        druks_db,
        "listed_alone",
        "navigation: [Product, Peer]\n"
        + LISTED_PEERS.replace("    inputs:\n      - {name: product}\n", ""),
    )
    product = await add_row(druks_db, records.Product, {"name": "druks"})

    async with asgi_client(mount_app_files()) as client:
        peers = (await client.get("/api/apps/listed_alone/pages/peer")).json()
        page = (await client.get(f"/api/apps/listed_alone/pages/product/{product}/peers")).json()

    assert empty_add(peers)["label"] == "Add Peer"
    assert next(blocks_of(page, "empty_state"))["title"] == "No Peers yet"


async def test_a_form_of_the_page_of_a_row_sends_an_empty_value_as_no_value(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "row_empty", PAGE_RECORDS)
    peer = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks", "score": 12})

    async with asgi_client(mount_app_files()) as client:
        edited = await client.patch(
            f"/api/apps/row_empty/actions/records/peer/{peer}/edit", json={"score": ""}
        )
        started = await client.post(
            f"/api/apps/row_empty/actions/records/peer/{peer}/workflows/compare_peer/start",
            json={"score": "", "depth": ""},
        )
        keyless = await client.patch(
            f"/api/apps/row_empty/actions/records/peer/{peer}/edit", json={"repo": ""}
        )

    assert edited.status_code == 200
    table = records.Peer.__table__
    assert await druks_db.scalar(select(table.c.score).where(table.c.id == peer)) is None
    assert started.status_code == 202
    assert keyless.status_code == 422


async def test_a_row_keeps_its_question_while_another_workflow_runs(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "row_runs", PAGE_RECORDS)
    peer_id = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    peer = await druks_db.get(records.Peer, peer_id)
    question = await seed_run(
        druks_db,
        kind="row_runs.compare_peer",
        subject=peer,
        state="parked",
        input_gate="ask",
        input_request={"presentation": "in_app", "controls": ["approve"], "questions": []},
    )
    waiting = await seed_run(druks_db, kind=question.kind, subject=peer, state="scheduled")
    watching = await seed_run(druks_db, kind="row_runs.watch_peer", subject=peer)

    # Both workflows need a dequeued run so queue order alone cannot give the question priority.
    for run in (question, waiting, watching):
        await druks_db.execute(
            update(workflow_status)
            .where(workflow_status.c.workflow_uuid == run.id)
            .values(queue_partition_key=f"{run.kind}:{peer_id}")
        )

    async with call_as(await Account.get_or_create(druks_db, "ana@example.com")) as client:
        path = f"/api/apps/row_runs/pages/peer/{peer_id}"
        page = (await client.get(path)).json()

    status = page["status"]["status"]
    assert (status["run"], status["gate"]) == (question.id, "ask")
    assert read_question_card(page)["status"] == status


async def test_a_row_shows_the_active_workflow_after_another_finishes(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "row_work", PAGE_RECORDS)
    peer_id = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    peer = await druks_db.get(records.Peer, peer_id)
    watching = await seed_run(druks_db, kind="row_work.watch_peer", subject=peer)
    await seed_run(druks_db, kind="row_work.compare_peer", subject=peer, state="finished")

    async with call_as(await Account.get_or_create(druks_db, "ana@example.com")) as client:
        page = (await client.get("/api/apps/row_work/pages/peer")).json()

    [row] = next(blocks_of(page, "table"))["rows"]
    assert row["cells"][0]["work"]["kind"] == watching.kind


async def test_a_list_tab_shows_the_last_success_in_the_header(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "row_finish", PAGE_RECORDS)
    peer_id = await add_row(druks_db, records.Peer, {"repo": "getdruks/druks"})
    peer = await druks_db.get(records.Peer, peer_id)
    first = await seed_run(druks_db, kind="row_finish.compare_peer", subject=peer, state="finished")
    await seed_run(druks_db, kind="row_finish.watch_peer", subject=peer, state="finished")
    finished = datetime(2099, 12, 22, 15, 56, tzinfo=UTC)
    await druks_db.execute(
        update(workflow_status)
        .where(workflow_status.c.workflow_uuid == first.id)
        .values(updated_at=int(finished.timestamp() * 1000))
    )
    await druks_db.refresh(first, ["updated_at"])

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get(f"/api/apps/row_finish/pages/peer/{peer_id}/features")).json()

    assert not page["description"]
    assert page["status"]["status"]["kind"] == first.kind
    assert page["status"]["status"]["finishedAt"] == "2099-12-22T15:56:00Z"


async def test_the_page_of_a_row_with_the_sign_in_of_another_person_is_empty(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_row_page")

    async with call_as(ana) as client:
        path = f"/api/apps/mail_row_page/pages/mailbox/{row.id}"
        own = (await client.get(path)).json()
    async with call_as(bo) as client:
        page = (await client.get(f"/api/apps/mail_row_page/pages/mailbox/{row.id}")).json()

    assert own["title"] == "Ana@Example.com"
    _, fields = read_row_form(own)
    assert (list(fields), own["controls"][-1]["label"]) == (["label"], "Sort mail")
    assert page["title"] == "This Mailbox is not here"
    assert page["blocks"][0]["block"] == "empty_state"


async def add_editable_mailbox(manifests, druks_db, name):
    editable = MAILBOXES.replace("key: true}", "key: true, editable: true}")
    await load_records(manifests, druks_db, name, editable)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    await sign_in_to_gmail(druks_db, ana, "Ana@Example.com")

    async with call_as(ana) as client:
        added = await client.post(
            f"/api/apps/{name}/actions/records/mailbox/add", json={"account": "ana@example.com"}
        )
    return ana, f"/api/apps/{name}/pages/mailbox/{added.json()['id']}"


async def test_the_edit_form_of_a_row_starts_on_its_sign_in(manifests, declared_services, druks_db):
    ana, path = await add_editable_mailbox(manifests, druks_db, "mail_edit_form")
    async with call_as(ana) as client:
        page = (await client.get(path)).json()

    _, fields = read_row_form(page)
    account = fields["account"]
    assert (account["name"], account["value"], account["field"]) == (
        "account",
        "Ana@Example.com",
        "select",
    )


async def test_the_edit_form_links_to_a_new_sign_in_when_the_row_has_a_revoked_one(
    manifests, declared_services, druks_db
):
    ana, path = await add_editable_mailbox(manifests, druks_db, "mail_reconnect")
    await druks_db.execute(
        update(VaultSecret)
        .where(VaultSecret.account_id == ana.id)
        .values(revoked_at=datetime.now(UTC))
    )

    async with call_as(ana) as client:
        add_page = (await client.get("/api/apps/mail_reconnect/pages/mailbox")).json()
        page = (await client.get(path)).json()

    _, fields = read_row_form(page)
    assert not fields["account"]["options"]
    [notice] = blocks_of(page, "callout")
    assert (
        notice["controls"][0]["url"]
        == add_page["forms"]["add_mailbox"]["inputs"]["account"]["connect"]
    )


async def test_a_subject_link_opens_the_generated_page_for_its_row(
    manifests, declared_services, druks_db
):
    await load_records(manifests, druks_db, "row_links", PAGE_RECORDS)
    app = get_app("row_links")

    pages = {page.name: page for page in app.pages()}
    link = ui.Link(
        "Druks", subject=ui.Follows(subject_app="row_links", subject_type="peer", subject_id="7")
    )

    assert {name: page.route for name, page in pages.items()} == {
        "app:overview": "/",
        "add:peer": "/peer/add",
        "add:product": "/product/add",
        "list:peer": "/peer",
        "list:product": "/product",
        "peer": "/peer/{row_id}",
        "peer.features": "/peer/{row_id}/features",
        "product": "/product/{row_id}",
    }
    assert link.get_address(app.name, app.pages()) == "/row_links/peer/7"
    assert app.pages() == list(pages.values())


@contextlib.contextmanager
def load_plan_app(manifests, tmp_path, monkeypatch, name, pages):
    package = tmp_path / f"{name}_code"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "pages.py").write_text(textwrap.dedent(pages))
    monkeypatch.syspath_prepend(tmp_path)
    (manifests / "plans.yaml").write_text(
        PYTHON_APP_FILE.replace("vendor_review", name)
        + "workflows:\n  - {name: check, record: Plan, steps: [{name: check, run: 'true'}]}\n"
        + f"python: {package.name}\n"
    )
    loader.load_installed_apps()

    try:
        yield get_app(name)
    finally:
        for module in list(sys.modules):
            if module.startswith(package.name):
                del sys.modules[module]


async def test_a_page_of_the_python_package_for_a_record_replaces_the_page_of_its_rows(
    manifests, tmp_path, monkeypatch
):
    code = """
        from druks import ui

        from plan_pages_code.manifest import Plan


        @ui.page("/reports")
        async def reports():
            return ui.Page("Reports")


        @ui.page("/plans/{plan_id}", subject=Plan)
        async def plan_detail(plan_id: int):
            return ui.Page("Plan")
    """
    with load_plan_app(manifests, tmp_path, monkeypatch, "plan_pages", code) as app:
        app.navigation = ["reports"]
        pages = app.pages()
        again = app.pages()
        assert [page.route for page in app.navigation_pages()] == ["/reports"]

    assert [page.name for page in pages if page.subject] == ["plan_detail"]
    assert again == pages


async def test_the_package_page_at_the_list_path_replaces_the_list(
    manifests, tmp_path, monkeypatch, druks_db
):
    pages = """
        from druks import ui


        @ui.page("/plan", label="Plans")
        async def catalogue():
            return ui.Page("Plan catalogue")
    """

    with load_plan_app(manifests, tmp_path, monkeypatch, "plan_list", pages) as app:
        [listing] = app.navigation_pages()
        connection = await druks_db.connection()
        await connection.run_sync(change_file_tables)
        async with asgi_client(mount_app_files()) as client:
            home = (await client.get("/api/apps/plan_list/pages")).json()
            page = (await client.get(f"/api/apps/plan_list/pages{listing.route}")).json()
            plan = await add_row(
                druks_db, sys.modules["plan_list_code.manifest"].Plan, {"code": "one"}
            )
            row = (await client.get(f"/api/apps/plan_list/pages/plan/{plan}")).json()

    assert home["title"] == "Plans"
    assert page["title"] == "Plan catalogue"
    [parent] = row["parents"]
    assert parent["page"] == listing.name == "catalogue"


async def test_the_list_opens_the_package_page_at_the_add_path(
    manifests, tmp_path, monkeypatch, druks_db
):
    pages = """
        from druks import ui


        @ui.page("/plan/add", label="New plan")
        async def draft_plan():
            return ui.Page("Draft a plan")
    """

    with load_plan_app(manifests, tmp_path, monkeypatch, "plan_add", pages) as app:
        routes = {page.name: page.route for page in app.pages()}
        connection = await druks_db.connection()
        await connection.run_sync(change_file_tables)
        async with asgi_client(mount_app_files()) as client:
            listing = (await client.get("/api/apps/plan_add/pages/plan")).json()
            add = empty_add(listing)
            add_path = routes[add["page"]]
            page = (await client.get(f"/api/apps/plan_add/pages{add_path}")).json()

    assert (add["label"], add["tone"]) == ("New plan", "primary")
    assert page["title"] == "Draft a plan"


HOME_WORKFLOWS = """
  - name: stock_shelves
    label: Stock now
    runs:
      onDemand: true
    inputs:
      - {name: floor, type: text, default: ground}
      - name: crates
        many: true
        maxItems: 3
        default: [{size: 2, note: null}]
        fields:
          - {name: size, type: number}
          - {name: note, type: text, optional: true}
      - name: brief
        optional: true
        fields:
          - {name: goal, type: text}
    steps:
      - {name: stock, run: "true"}
  - name: nest_shelves
    runs:
      onDemand: true
    inputs:
      - name: rooms
        many: true
        fields:
          - name: walls
            many: true
            fields:
              - {name: width, type: number}
    steps:
      - {name: nest, run: "true"}
"""


async def test_one_list_keeps_overview_for_a_workflow_that_starts_without_a_record(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "one_shelf", SHELVES)
    await add_row(druks_db, records.Shelf, {"code": "first"})
    pages = get_app("one_shelf").navigation_pages()

    async with asgi_client(mount_app_files()) as client:
        home = (await client.get("/api/apps/one_shelf/pages")).json()

    assert [(page.route, page.label) for page in pages] == [("/", "Overview"), ("/shelf", "Shelfs")]
    start, add = home["controls"]
    assert add["label"] == "Add Shelf"
    assert start["operation"] == "start_count_shelves"


async def test_overview_lists_the_five_newest_runs(
    manifests, declared_services, druks_db, monkeypatch
):
    monkeypatch.setattr(Run, "list_inputs", AsyncMock(return_value={}))
    records = await load_records(manifests, druks_db, "stock_runs", SHELVES + HOME_WORKFLOWS)
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    stock = "stock_runs.stock_shelves"
    await seed_run(druks_db, kind=stock)
    runs = [
        await seed_run(druks_db, kind=stock, state="finished"),
        await seed_run(druks_db, kind=stock, state="failed"),
        await seed_run(druks_db, kind=stock, state="cancelled"),
        await seed_question(druks_db, "stock_runs.nest_shelves", None, bo),
        await seed_run(druks_db, kind=stock),
    ]
    book = await add_row(druks_db, records.Book, {"title": "one"})
    row = await druks_db.get(records.Book, book)
    # A run that an add started is activity too.
    await seed_run(druks_db, kind="stock_runs.read_book", subject=row)

    async with call_as(await Account.get_or_create(druks_db, "ana@example.com")) as client:
        page = (await client.get("/api/apps/stock_runs/pages")).json()

    recent = next(block for block in page["blocks"] if block.get("name") == "recent")
    [table] = recent["blocks"]
    assert recent["title"] == "Recent activity"
    items = table["items"]
    assert [(item["text"], item["state"]["label"]) for item in items] == [
        ("one", "Working"),
        ("Stock now", "Working"),
        ("Nest shelves", "Waiting for bo"),
        ("Stock now", "Stopped"),
        ("Stock now", "Failed"),
    ]
    assert [item["link"]["url"] for item in items[1:]] == [f"/runs/{run.id}" for run in runs[:0:-1]]
    assert page["blocks"][0]["title"] == "Needs you"


async def test_overview_puts_more_than_two_starts_in_a_menu(manifests, declared_services, druks_db):
    third = """
  - name: sweep_floor
    runs: {onDemand: true}
    steps:
      - {name: sweep, run: "true"}
"""
    await load_records(manifests, druks_db, "stock_menu", SHELVES + HOME_WORKFLOWS + third)

    async with asgi_client(mount_app_files()) as client:
        page = (await client.get("/api/apps/stock_menu/pages")).json()

    [menu] = page["controls"]
    assert (menu["block"], menu["label"]) == ("menu", "Start a task")
    labels = [start["label"] for start in menu["controls"]]
    assert labels == ["Count shelves", "Stock now", "Sweep floor"]


COPY_REVIEW = (
    POST_LISTS
    + """
  - name: review_copy
    label: Approve the post
    record: Copy
    runs: {onDemand: true}
    steps:
      - {name: review, run: "true"}
"""
)


async def seed_question(session, kind, subject, approver):
    return await seed_run(
        session,
        kind=kind,
        subject=subject,
        state="parked",
        input_gate="ask",
        input_request={"presentation": "in_app", "approver": approver.username},
    )


async def read_waiting_counts(account):
    api = mount_app_files(account)
    api.include_router(inbox_router)
    async with asgi_client(api) as client:
        return (await client.get("/api/inbox/waiting")).json()


async def test_the_dock_refreshes_overview_and_only_the_page_of_a_row_that_shows_listed_states(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "shelf_refresh", SHELVES)
    shelf = await add_row(druks_db, records.Shelf, {"code": "first"})
    book = await add_row(druks_db, records.Book, {"title": "one"})

    async with asgi_client(mount_app_files()) as client:
        overview = (await client.get("/api/apps/shelf_refresh/pages")).json()
        shelf_page = (await client.get(f"/api/apps/shelf_refresh/pages/shelf/{shelf}")).json()
        book_page = (await client.get(f"/api/apps/shelf_refresh/pages/book/{book}")).json()

    assert overview["isRefreshedWithDock"] is True
    # A shelf shows the state of its books, and no stream of the shelf reports it.
    assert shelf_page["isRefreshedWithDock"] is True
    assert "isRefreshedWithDock" not in book_page


async def test_overview_shows_each_question_without_a_record_that_the_dock_counts(
    manifests, declared_services, druks_db, monkeypatch
):
    monkeypatch.setattr(Run, "list_inputs", AsyncMock(return_value={}))
    await load_records(manifests, druks_db, "stock_review", "workflows:" + HOME_WORKFLOWS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    first = await seed_question(druks_db, "stock_review.stock_shelves", None, ana)
    first.input_requested_at = datetime(2026, 1, 1, tzinfo=UTC)
    second = await seed_question(druks_db, "stock_review.stock_shelves", None, ana)
    await seed_question(druks_db, "stock_review.stock_shelves", None, bo)

    Run.list_inputs.return_value = {first.id: {"floor": "upper"}}
    counts = await read_waiting_counts(ana)
    async with call_as(ana) as client:
        page = (await client.get("/api/apps/stock_review/pages")).json()

    section = page["blocks"][0]
    assert section["title"] == "Needs you"
    rows = section["blocks"][0]["items"]
    assert len(rows) == section["count"] == counts["byPage"]["/stock_review"] == 2
    assert rows[0]["text"] == "Stock now"
    assert rows[0]["meta"] == "Floor: upper"
    assert rows[0]["askedAt"] == "2026-01-01T00:00:00Z"
    assert [(item["button"], item["link"]["url"]) for item in rows] == [
        ("Review", f"/runs/{first.id}"),
        ("Review", f"/runs/{second.id}"),
    ]


async def test_overview_orders_questions_with_and_without_row_pages_by_wait(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "shelf_review", SHELVES)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    book = await add_row(druks_db, records.Book, {"title": "Notes"})
    await seed_question(
        druks_db, "shelf_review.read_book", await druks_db.get(records.Book, book), ana
    )
    loan = SimpleNamespace(identity={"app": "shelf_review", "type": "loan", "id": "7"}, key="ana")
    question = await seed_question(druks_db, "shelf_review.count_shelves", loan, ana)
    question.input_requested_at = datetime(2026, 1, 1, tzinfo=UTC)
    await druks_db.flush()

    async with call_as(ana) as client:
        page = (await client.get("/api/apps/shelf_review/pages")).json()

    [table] = page["blocks"][0]["blocks"]
    assert [item["text"] for item in table["items"]] == ["ana", "Notes"]
    assert table["items"][1]["link"]["subject"]["subjectId"] == str(book)


async def test_overview_opens_the_row_of_each_question_longest_wait_first(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_review", COPY_REVIEW)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    post = await add_row(druks_db, records.Post, {"code": "video", "name": "Launch video"})
    copy = await add_row(druks_db, records.Copy, {"code": "News", "_post_id": post})
    topic = await add_row(druks_db, records.Conversation, {"topic": "Price"})
    await seed_question(
        druks_db, "post_review.answer", await druks_db.get(records.Conversation, topic), ana
    )
    question = await seed_question(
        druks_db, "post_review.review_copy", await druks_db.get(records.Copy, copy), ana
    )
    question.input_requested_at = datetime(2026, 1, 1, tzinfo=UTC)
    await druks_db.flush()

    async with call_as(ana) as client:
        page = (await client.get("/api/apps/post_review/pages")).json()
        attention = page["blocks"][0]
        assert attention["title"] == "Needs you"
        first, second = attention["blocks"][0]["items"]
        assert (first["text"], first["meta"], first["askedAt"], first["button"]) == (
            "News",
            "Approve the post",
            "2026-01-01T00:00:00Z",
            "Review",
        )
        assert (second["text"], second["meta"]) == ("Price", "Answer")
        assert second["link"]["subject"]["subjectId"] == str(topic)
        subject = first["link"]["subject"]
        subject_type, subject_id = subject["subjectType"], subject["subjectId"]
        assert (subject_type, subject_id) == ("copy", str(copy))

        opened = (
            await client.get(f"/api/apps/post_review/pages/{subject_type}/{subject_id}")
        ).json()

    assert opened["status"]["status"]["run"] == question.id


async def test_overview_uses_the_listed_rows_own_titles_in_both_tables(
    manifests, declared_services, druks_db
):
    """Each title opens the listed row that needs attention."""
    app_file = POST_LISTS.replace(
        "records:",
        """records:
  - name: Folder
    fields:
      - {name: topics, type: Conversation, many: true}""",
    )
    records = await load_records(manifests, druks_db, "topic_folders", app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    folder = await add_row(druks_db, records.Folder, {})
    topics = []
    for topic in ("Price", "Launch"):
        row_id = await add_row(
            druks_db, records.Conversation, {"topic": topic, "_folder_id": folder}
        )
        topics.append(await druks_db.get(records.Conversation, row_id))
    await seed_question(druks_db, "topic_folders.answer", topics[0], ana)
    await seed_run(
        druks_db,
        kind="topic_folders.answer",
        subject=topics[1],
        state="failed",
        failure="No reply.",
    )

    async with call_as(ana) as client:
        page = (await client.get("/api/apps/topic_folders/pages")).json()

    questions, failures, *_ = page["blocks"]
    for section, label, topic in zip(
        [questions, failures], ["Price", "Launch"], topics, strict=True
    ):
        [item] = section["blocks"][0]["items"]
        assert (item["text"], item["link"]["subject"]["subjectId"]) == (label, str(topic.id))


async def test_overview_shows_only_the_failure_that_gives_the_row_its_status(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "peer_failures", PAGE_RECORDS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    active_id = await add_row(druks_db, records.Peer, {"repo": "acme/one"})
    failed_id = await add_row(druks_db, records.Peer, {"repo": "acme/two"})
    active_peer = await druks_db.get(records.Peer, active_id)
    failed_peer = await druks_db.get(records.Peer, failed_id)
    await seed_run(druks_db, kind="peer_failures.compare_peer", subject=active_peer, state="failed")
    await seed_run(druks_db, kind="peer_failures.watch_peer", subject=active_peer)
    failure = await seed_run(
        druks_db, kind="peer_failures.compare_peer", subject=failed_peer, state="failed"
    )
    await seed_call(
        druks_db, failure, "compare", status="failed", last_error="The file is missing."
    )

    async with call_as(ana) as client:
        page = (await client.get("/api/apps/peer_failures/pages")).json()

    failed = page["blocks"][0]
    assert failed["title"] == "Failed"
    [item] = failed["blocks"][0]["items"]
    assert (item["text"], item["button"]) == ("acme/two", "Open")
    assert item["link"]["subject"] == {
        "subjectApp": "peer_failures",
        "subjectType": "peer",
        "subjectId": str(failed_id),
    }
    assert item["detail"] == "The file is missing."
    assert item["state"]["label"] == "Failed"
    assert datetime.fromisoformat(item["askedAt"]) == failure.updated_at


@pytest.mark.parametrize("state", ["failed", "cancelled"])
async def test_overview_shows_no_line_under_the_title_when_work_stops_without_a_reason(
    manifests, declared_services, druks_db, state
):
    name = f"peer_{state}"
    records = await load_records(manifests, druks_db, name, PAGE_RECORDS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    row_id = await add_row(druks_db, records.Peer, {"repo": "acme/one"})
    peer = await druks_db.get(records.Peer, row_id)
    await seed_run(druks_db, kind=f"{name}.watch_peer", subject=peer, state=state)

    async with call_as(ana) as client:
        overview = (await client.get(f"/api/apps/{name}/pages")).json()

    [table] = overview["blocks"][0]["blocks"]
    [item] = table["items"]
    assert not item["detail"]
    assert item["state"]["label"] == ("Failed" if state == "failed" else "Stopped")


async def add_failed_mailbox(manifests, session, name):
    """Ana's workflow failed on Bo's mailbox. Only Bo can see the row."""
    records = await load_records(manifests, session, name, MAILBOXES + HOME_WORKFLOWS)
    ana = await Account.get_or_create(session, "ana@example.com")
    bo = await Account.get_or_create(session, "bo@example.com")
    sign_in = await sign_in_to_gmail(session, bo, "bo@example.com")
    row_id = await add_row(session, records.Mailbox, {"account": sign_in})
    await seed_run(
        session,
        kind=f"{name}.sort_mail",
        subject=await session.get(records.Mailbox, row_id),
        account_id=ana.id,
        state="failed",
        failure="The folder is missing.",
    )
    return ana, bo, records


async def test_overview_leaves_out_a_failure_on_another_persons_row(
    manifests, declared_services, druks_db
):
    ana, _, _ = await add_failed_mailbox(manifests, druks_db, "mail_overview")

    async with call_as(ana) as client:
        page = (await client.get("/api/apps/mail_overview/pages")).json()

    assert page["blocks"][0]["blocks"] == [{"block": "text", "text": "Nothing needs you."}]


async def test_overview_and_the_list_show_a_failure_that_the_row_owner_cannot_retry(
    manifests, declared_services, druks_db
):
    _, bo, records = await add_failed_mailbox(manifests, druks_db, "mail_status")
    failed_id = await druks_db.scalar(select(records.Mailbox.__table__.c.id))
    other = await sign_in_to_gmail(druks_db, bo, "other@example.com", sub="2")
    await add_row(druks_db, records.Mailbox, {"account": other})

    async with call_as(bo) as client:
        overview = (await client.get("/api/apps/mail_status/pages")).json()
        listing = (await client.get("/api/apps/mail_status/pages/mailbox")).json()
        row = (await client.get(f"/api/apps/mail_status/pages/mailbox/{failed_id}")).json()

    assert overview["blocks"][0]["title"] == "Failed"
    [item] = next(blocks_of(overview, "list"))["items"]
    assert (item["text"], item["link"]["subject"]["subjectId"]) == (
        "bo@example.com",
        str(failed_id),
    )
    assert item["detail"] == "The folder is missing."
    assert not item["retry"]
    first = next(blocks_of(listing, "table"))["rows"][0]
    for status in (first["cells"][0]["work"], read_question_card(row)["status"]):
        assert (status["state"], status["failure"], status["canRetry"]) == (
            "failed",
            "The folder is missing.",
            False,
        )


async def test_the_row_links_to_the_callers_questions_in_overview_order(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "peer_questions", PAGE_RECORDS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    peer_id = await add_row(druks_db, records.Peer, {"repo": "acme/site"})
    other_id = await add_row(druks_db, records.Peer, {"repo": "acme/shop"})
    product_id = await add_row(druks_db, records.Product, {"name": "site"})
    peer = await druks_db.get(records.Peer, peer_id)
    other = await druks_db.get(records.Peer, other_id)
    product = await druks_db.get(records.Product, product_id)
    await seed_question(druks_db, "peer_questions.watch_peer", peer, ana)
    await seed_question(druks_db, "peer_questions.compare_peer", peer, ana)
    await seed_question(druks_db, "peer_questions.watch_peer", other, bo)
    first = await seed_question(druks_db, "peer_questions.watch_product", product, ana)
    first.input_requested_at = datetime(2026, 1, 1, tzinfo=UTC)
    await druks_db.flush()

    async with call_as(ana) as client:
        overview = (await client.get("/api/apps/peer_questions/pages")).json()
        page = (await client.get(f"/api/apps/peer_questions/pages/product/{product_id}")).json()

    [table] = overview["blocks"][0]["blocks"]
    assert page["questionLinks"] == [item["link"] for item in table["items"]]
    assert [link["subject"] for link in page["questionLinks"]] == [
        {"subjectApp": "peer_questions", "subjectType": "product", "subjectId": str(product_id)},
        {"subjectApp": "peer_questions", "subjectType": "peer", "subjectId": str(peer_id)},
    ]


async def test_a_row_lists_its_question_only_for_the_person_who_is_asked(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "product_questions", PAGE_RECORDS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    product_id = await add_row(druks_db, records.Product, {"name": "site"})
    product = await druks_db.get(records.Product, product_id)
    question = await seed_question(druks_db, "product_questions.watch_product", product, bo)
    path = f"/api/apps/product_questions/pages/product/{product_id}"

    async with call_as(ana) as client:
        ana_page = (await client.get(path)).json()
    async with call_as(bo) as client:
        bo_page = (await client.get(path)).json()

    assert ana_page["questionLinks"] == []
    controls = read_question_card(ana_page)
    assert (controls["block"], controls["title"]) == ("callout", "Waiting for bo")
    assert not controls["controls"]
    assert read_question_card(bo_page)["status"]["run"] == question.id

    [link] = bo_page["questionLinks"]
    assert link["subject"] == {
        "subjectApp": "product_questions",
        "subjectType": "product",
        "subjectId": str(product_id),
    }


async def test_the_row_header_and_gate_show_the_failed_workflow(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "peer_failure", PAGE_RECORDS)
    peer_id = await add_row(druks_db, records.Peer, {"repo": "acme/site"})
    peer = await druks_db.get(records.Peer, peer_id)
    failed = await seed_run(
        druks_db,
        kind="peer_failure.compare_peer",
        subject=peer,
        state="failed",
        failure="The file is missing.",
    )
    finished_at = datetime(2099, 1, 2, tzinfo=UTC)
    await druks_db.execute(
        update(workflow_status)
        .where(workflow_status.c.workflow_uuid == failed.id)
        .values(updated_at=int(finished_at.timestamp() * 1000))
    )
    await druks_db.refresh(failed, ["updated_at"])

    ana = await Account.get_or_create(druks_db, "ana@example.com")
    async with call_as(ana) as client:
        page = (await client.get(f"/api/apps/peer_failure/pages/peer/{peer_id}")).json()

    controls = read_question_card(page)
    assert controls["block"] == "gate_controls"
    status = controls["status"]
    assert status["label"] == page["status"]["status"]["label"] == "Compare again"
    assert status["failure"] == "The file is missing."
    assert status["finishedAt"] == "2099-01-02T00:00:00Z"
    assert status["canRetry"] is True


async def test_the_retry_names_the_row_by_the_title_that_it_has_now(
    manifests, declared_services, druks_db, monkeypatch
):
    records = await load_records(manifests, druks_db, "post_retry", POSTS)
    post_id = await add_row(druks_db, records.Article, {"code": "launch", "name": "Launch video"})
    post = await druks_db.get(records.Article, post_id)
    failed = await seed_run(druks_db, kind="post_retry.write_post", subject=post, state="failed")
    table = records.Article.__table__
    await druks_db.execute(update(table).where(table.c.id == post_id).values(name="Launch day"))
    await druks_db.refresh(post)
    monkeypatch.setattr(Run, "retry", AsyncMock(return_value="next"))

    reply = await runs.retry_run(druks_db, failed.id)

    assert reply.run == "next"
    assert reply.message == "**Write post** started again for Launch day."


async def test_the_retry_of_a_workflow_that_must_not_overlap_names_the_run_that_holds_it_back(
    manifests, declared_services, druks_db, monkeypatch
):
    (manifests / "osv-scan-deps.yaml").write_text(WORKFLOW_FILES["osv-scan-deps.yaml"])
    loader.load_installed_apps()
    failed = await seed_run(druks_db, kind="osv-scan-deps", state="failed")
    monkeypatch.setattr(Run, "retry", AsyncMock(side_effect=RunOverlapError("earlier", None)))

    with pytest.raises(WorkflowBusy) as refused:
        await runs.retry_run(druks_db, failed.id)

    assert str(refused.value) == (
        "The workflow must not overlap, and it already has active run earlier. Wait for that "
        "run, or stop it. Then try again."
    )


async def test_a_question_on_another_persons_row_counts_only_in_the_total(
    manifests, declared_services, druks_db
):
    _, bo, mailbox = await add_mailbox(manifests, druks_db, "mail_waiting")
    await seed_run(
        druks_db,
        kind="mail_waiting.sort_mail",
        subject=mailbox,
        account_id=bo.id,
        state="parked",
        input_gate="ask",
        input_request={"presentation": "in_app"},
    )

    assert await read_waiting_counts(bo) == {"total": 1, "byApp": {}, "byPage": {}}


async def test_another_persons_question_keeps_the_row_out_of_both_tables(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "peer_question", PAGE_RECORDS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    row_id = await add_row(druks_db, records.Peer, {"repo": "acme/one"})
    peer = await druks_db.get(records.Peer, row_id)
    await seed_run(druks_db, kind="peer_question.compare_peer", subject=peer, state="failed")
    await seed_question(druks_db, "peer_question.watch_peer", peer, bo)

    async with call_as(ana) as client:
        page = (await client.get("/api/apps/peer_question/pages")).json()

    assert page["blocks"][0]["blocks"] == [{"block": "text", "text": "Nothing needs you."}]


@pytest.mark.parametrize(
    "name, navigation, expected",
    [
        (
            "post_counts",
            "[Post, Conversation]",
            {"/post_counts/post": 2, "/post_counts/conversation": 1},
        ),
        ("topic_counts", "[Conversation]", {"/topic_counts/conversation": 3}),
    ],
)
async def test_waiting_counts_each_row_on_its_nearest_list(
    manifests, declared_services, druks_db, name, navigation, expected
):
    app_file = COPY_REVIEW.replace("[Post, Conversation]", navigation)
    records = await load_records(manifests, druks_db, name, app_file)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    topic = await add_row(druks_db, records.Conversation, {"topic": "Launch"})
    post = await add_row(druks_db, records.Post, {"code": "video", "_conversation_id": topic})
    await seed_question(
        druks_db, f"{name}.answer", await druks_db.get(records.Conversation, topic), ana
    )
    await seed_question(druks_db, f"{name}.publish", await druks_db.get(records.Post, post), ana)
    for person in (ana, bo):
        copy = await add_row(druks_db, records.Copy, {"code": person.username, "_post_id": post})
        await seed_question(
            druks_db, f"{name}.review_copy", await druks_db.get(records.Copy, copy), person
        )

    counts = await read_waiting_counts(ana)

    assert counts["byPage"] == expected
    assert sum(counts["byPage"].values()) == counts["byApp"][name] == counts["total"]


async def test_questions_without_a_list_count_on_overview_and_the_tile(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "shelf_counts", SHELVES)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    book = await add_row(druks_db, records.Book, {"title": "Notes"})
    await seed_question(
        druks_db, "shelf_counts.read_book", await druks_db.get(records.Book, book), ana
    )
    await seed_question(druks_db, "shelf_counts.count_shelves", None, ana)
    shelf = await add_row(druks_db, records.Shelf, {"code": "first"})
    await seed_question(
        druks_db, "shelf_counts.sort_shelf", await druks_db.get(records.Shelf, shelf), ana
    )

    counts = await read_waiting_counts(ana)

    assert counts == {
        "total": 3,
        "byApp": {"shelf_counts": 3},
        "byPage": {"/shelf_counts": 2, "/shelf_counts/shelf": 1},
    }


async def test_two_questions_on_one_row_count_once_and_open_the_oldest_question(
    manifests, declared_services, druks_db
):
    rate_peer = '  - name: rate_peer\n    record: Peer\n    steps: [{name: rate, run: "true"}]\n'
    records = await load_records(manifests, druks_db, "peer_review", PAGE_RECORDS + rate_peer)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    row_id = await add_row(druks_db, records.Peer, {"repo": "acme/one"})
    peer = await druks_db.get(records.Peer, row_id)
    # The question for Bo is the oldest on the row, and it is not a question for Ana.
    for_bo = await seed_question(druks_db, "peer_review.rate_peer", peer, bo)
    for_bo.input_requested_at = datetime(2025, 12, 1, tzinfo=UTC)
    oldest = await seed_question(druks_db, "peer_review.compare_peer", peer, ana)
    oldest.input_requested_at = datetime(2026, 1, 1, tzinfo=UTC)
    await seed_question(druks_db, "peer_review.watch_peer", peer, ana)
    # On the other row, Bo waits and another workflow works.
    other_id = await add_row(druks_db, records.Peer, {"repo": "acme/two"})
    other = await druks_db.get(records.Peer, other_id)
    other_for_bo = await seed_question(druks_db, "peer_review.rate_peer", other, bo)
    await seed_run(druks_db, kind="peer_review.compare_peer", subject=other, state="running")

    counts = await read_waiting_counts(ana)
    async with call_as(ana) as client:
        overview = (await client.get("/api/apps/peer_review/pages")).json()
        page = (await client.get(f"/api/apps/peer_review/pages/peer/{row_id}")).json()
        other_page = (await client.get(f"/api/apps/peer_review/pages/peer/{other_id}")).json()

    assert counts == {"total": 2, "byApp": {"peer_review": 1}, "byPage": {"/peer_review/peer": 1}}
    [item] = next(blocks_of(overview, "list"))["items"]
    assert item["meta"] == "Compare again"

    assert page["status"]["status"]["run"] == oldest.id
    assert other_page["status"]["status"]["run"] == other_for_bo.id


async def test_the_dock_refreshes_a_list_only_when_it_omits_rows(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_refresh", POST_LISTS)
    await druks_db.execute(
        insert(records.Post.__table__), [{"code": f"post-{index}"} for index in range(100)]
    )

    async with asgi_client(mount_app_files()) as client:
        complete_list = (await client.get("/api/apps/post_refresh/pages/post")).json()
        await add_row(druks_db, records.Post, {"code": "extra"})
        limited_list = (await client.get("/api/apps/post_refresh/pages/post")).json()

    assert "isRefreshedWithDock" not in complete_list
    assert limited_list["isRefreshedWithDock"] is True
    _, rows = read_table(limited_list, "post")
    assert len(rows) == 100


async def test_a_list_puts_the_callers_questions_then_failures_before_the_cutoff(
    manifests, declared_services, druks_db
):
    records = await load_records(manifests, druks_db, "post_priority", POST_LISTS)
    ana = await Account.get_or_create(druks_db, "ana@example.com")
    bo = await Account.get_or_create(druks_db, "bo@example.com")
    for code, person in (("first", ana), ("second", ana), ("third", bo)):
        post = await add_row(druks_db, records.Post, {"code": code, "name": code})
        question = await seed_question(
            druks_db, "post_priority.publish", await druks_db.get(records.Post, post), person
        )
        # A tie in the time asked leaves the newest row first.
        question.input_requested_at = datetime(2026, 1, 1, tzinfo=UTC)
    for code in ("fourth", "fifth"):
        post = await add_row(druks_db, records.Post, {"code": code, "name": code})
        await seed_run(
            druks_db,
            kind="post_priority.publish",
            subject=await druks_db.get(records.Post, post),
            state="failed",
        )
    await druks_db.execute(
        insert(records.Post.__table__),
        [{"code": f"post-{index}", "name": f"post-{index}"} for index in range(100)],
    )

    path = "/api/apps/post_priority/pages/post"
    async with call_as(ana) as client:
        ana_page = (await client.get(path)).json()
    async with call_as(bo) as client:
        bo_page = (await client.get(path)).json()

    _, ana_rows = read_table(ana_page, "post")
    _, bo_rows = read_table(bo_page, "post")
    assert [row[0][0] for row in ana_rows[:6]] == [
        "second",
        "first",
        "fifth",
        "fourth",
        "post-99",
        "post-98",
    ]
    assert [row[0][0] for row in bo_rows[:4]] == ["third", "fifth", "fourth", "post-99"]


async def test_the_home_page_starts_each_workflow_with_no_record_that_runs_on_demand(
    manifests, declared_services, druks_db, monkeypatch
):
    monkeypatch.setattr(Run, "list_inputs", AsyncMock(return_value={}))
    await load_records(
        manifests, druks_db, "home_starts", "navigation: [Shelf, Book]\n" + SHELVES + HOME_WORKFLOWS
    )
    run = await seed_run(druks_db, kind="home_starts.stock_shelves")

    async with call_as(await Account.get_or_create(druks_db, "ana@example.com")) as client:
        page = (await client.get("/api/apps/home_starts/pages")).json()

    assert page["title"] == "Home Starts"
    attention, _, note, chat = page["blocks"]
    assert chat["url"] == "/chat"
    assert attention["blocks"] == [{"block": "text", "text": "Nothing needs you."}]
    menu, count = page["controls"]
    stock, add = menu["controls"]
    assert add["label"] == "Add Shelf"
    assert (count["label"], count["tone"]) == ("Count shelves", "primary")
    assert (stock["label"], stock["tone"]) == ("Stock now", "default")
    assert (stock["operation"], stock["arguments"]) == ("start_stock_shelves", {})
    # The page of the run and Chat name the workflow as its button does.
    assert await run.get_label() == "Stock now"
    floor, crates, _ = stock["fields"]
    assert (floor["field"], floor["value"], floor["isRequired"]) == ("text", "ground", True)
    assert (crates["field"], crates["isMany"], crates["maxRows"], crates["value"]) == (
        "rows",
        True,
        3,
        [{"size": 2, "note": None}],
    )
    assert note == {
        "block": "text",
        "text": "“Nest shelves” is started from Chat: a form cannot hold its inputs.",
    }


async def test_a_start_from_the_rows_of_a_form_gives_the_workflow_its_rows(
    manifests, declared_services, druks_db, monkeypatch
):
    await load_records(manifests, druks_db, "rows_start", SHELVES + HOME_WORKFLOWS)
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("rows_start.stock_shelves"), "start", start)
    path = "/api/apps/rows_start/actions/workflows/stock_shelves/start"

    async with asgi_client(mount_app_files()) as client:
        answer = await client.post(
            path,
            json={
                "crates": [{"size": 1, "note": None}, {"size": 4, "note": "top"}],
                "brief": {"goal": "a"},
            },
        )
        # A form sends an empty cell as null.
        refused = await client.post(path, json={"crates": [{"size": None, "note": "a"}]})

    assert answer.status_code == 202
    assert answer.json() == {"id": "run-1", "message": "“Stock now” started."}
    assert started == [
        {
            "floor": "ground",
            "crates": [{"size": 1, "note": None}, {"size": 4, "note": "top"}],
            "brief": {"goal": "a"},
        }
    ]
    assert refused.json()["detail"][0]["loc"][:4] == ["body", "crates", 0, "size"]


async def test_the_add_form_and_start_action_show_structured_inputs_as_rows(
    manifests, declared_services, druks_db, pinger
):
    records = await load_records(manifests, druks_db, "rows_forms", NO_FORMS)
    brief = await add_row(druks_db, records.Brief, {"topic": "dune"})

    async with asgi_client(mount_app_files()) as client:
        add_page = (await client.get("/api/apps/rows_forms/pages/brief/add")).json()
        row = (await client.get(f"/api/apps/rows_forms/pages/brief/{brief}")).json()

    [_, sources] = add_page["blocks"][0]["fields"]
    assert (sources["name"], sources["field"]) == ("sources", "rows")
    [start] = row["controls"]
    [field] = start["fields"]
    assert (field["name"], field["field"]) == ("sources", "rows")


WORKFLOW_FILES = {
    "osv-scan-deps.yaml": """
apiVersion: druks/v1
kind: Workflow
name: osv-scan-deps
description: Scans the dependencies of a repository.
runs:
  onDemand: true
inputs:
  - {name: depth, type: number, default: 2}
steps:
  - {name: scan, run: "true"}
""",
    "nightly-sweep-repos.yaml": """
apiVersion: druks/v1
kind: Workflow
name: nightly-sweep-repos
steps:
  - {name: sweep, run: "true"}
""",
}


async def test_an_agent_lists_the_workflows_whose_file_names_its_slug(
    manifests, declared_services, druks_db
):
    (manifests / "scout-work.yaml").write_text(
        APP_FILE.replace("peer_tracker", "scout_work")
        + textwrap.dedent(
            """
            workflows:
              - name: scout_peers
                agent: peer-scout
                runs: {onDemand: true}
                steps:
                  - {name: scout, run: "true"}
              - name: count_peers
                runs: {onDemand: true}
                steps:
                  - {name: count, run: "true"}
            """
        )
    )
    (manifests / "sum-up-peers.yaml").write_text(
        WORKFLOW_FILES["nightly-sweep-repos.yaml"].replace("nightly-sweep-repos", "sum-up-peers")
        + "agent: peer-scout\n"
    )
    loader.load_installed_apps()
    owner = await Account.get_or_create(druks_db, "owner@example.com")
    agent = Agent(
        name="Peer scout",
        slug="peer-scout",
        description="Scouts peers",
        instructions="Scout.",
        skills=[],
        harness="claude",
        model="anthropic/claude-opus-4-7",
        owner_id=owner.id,
        is_private=False,
    )
    druks_db.add(agent)
    await druks_db.flush()
    api = FastAPI()
    api.include_router(agents_router)
    api.dependency_overrides[current_session_account] = lambda: owner

    async with asgi_client(api) as client:
        answer = await client.get(f"/api/agents/{agent.id}")

    assert answer.json()["workflows"] == [
        {"kind": "scout_work.scout_peers", "agent": "peer-scout"},
        {"kind": "sum-up-peers", "agent": "peer-scout"},
    ]


async def test_the_workflows_page_lists_each_workflow_file_that_runs_on_demand(
    manifests, declared_services, druks_db, monkeypatch
):
    for name, file in WORKFLOW_FILES.items():
        (manifests / name).write_text(file)
    loader.load_installed_apps()
    started = []

    async def start(inputs, subject=None):
        started.append(inputs)
        return "run-1"

    monkeypatch.setattr(get_workflow("osv-scan-deps"), "start", start)
    # The first account is an admin, and an admin sees each workflow of the folder.
    await Account.get_or_create(druks_db, "admin@example.com")

    async with call_as(await Account.get_or_create(druks_db, "ana@example.com")) as client:
        listed = (await client.get("/api/workflows")).json()
        detail = (await client.get("/api/workflows/osv-scan-deps")).json()
        posted = await client.post("/api/workflows/osv-scan-deps/start")

    [row] = listed["workflows"]
    assert (row["manifest"]["name"], row["manifest"]["description"]) == (
        "osv-scan-deps",
        "Scans the dependencies of a repository.",
    )
    [form] = detail["start"]["blocks"]
    assert (form["action"]["label"], form["fields"][0]["value"]) == ("Osv scan deps", 2)
    [operation] = detail["operations"]
    assert operation == {
        "id": "start_osv_scan_deps",
        "method": "POST",
        "path": "/api/workflows/osv-scan-deps/start",
    }
    assert posted.status_code == 202
    assert started == [{"depth": 2}]


async def test_the_workflows_list_with_no_workflow_file_is_empty(manifests, druks_db):
    loader.load_installed_apps()

    async with asgi_client(mount_app_files()) as client:
        listed = (await client.get("/api/workflows")).json()

    assert listed == {"workflows": []}


async def test_the_newest_run_of_a_workflow_is_the_newest_that_the_caller_may_see(
    manifests, declared_services, druks_db
):
    ana, bo, row = await add_mailbox(manifests, druks_db, "mail_latest")
    shared = await seed_run(druks_db, kind="mail_latest.sort_mail", subject=row, account_id=bo.id)
    owned = await seed_run(druks_db, kind="mail_latest.sort_mail", subject=row, account_id=ana.id)

    for_ana = await Run.list_latest_for_workflows(druks_db, ["mail_latest.sort_mail"], ana, limit=1)
    for_bo = await Run.list_latest_for_workflows(druks_db, ["mail_latest.sort_mail"], bo, limit=1)
    [recent] = await Run.list_recent(druks_db, [get_workflow("mail_latest.sort_mail")], bo, limit=1)

    assert [run.id for run in for_ana["mail_latest.sort_mail"]] == [owned.id]
    assert [run.id for run in for_bo["mail_latest.sort_mail"]] == [shared.id]
    assert recent.id == shared.id
